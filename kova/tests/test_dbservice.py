"""Managed databases on shared servers: API, authorization, quotas and real tenant isolation.

The real-server tests run when test servers are given (they are skipped otherwise), e.g.:
  KOVA_TEST_PG_ADMIN=postgresql://postgres:pw@127.0.0.1:55432/postgres
  KOVA_TEST_MYSQL_ADMIN=mysql://root:pw@127.0.0.1:53306
"""
import os
import unittest
from urllib.parse import urlsplit

from kova import dbservice

from .test_platform import PlatformCase


class FakeServer:
    """Records what Codeskys asks the database server to do."""
    instances = []

    def __init__(self, admin_url):
        self.calls, self.sizes, self.fail = [], {}, set()
        FakeServer.instances.append(self)

    def _do(self, op, *args):
        if op in self.fail:
            raise RuntimeError("server said: password authentication failed for user admin at 10.0.0.9")
        self.calls.append((op,) + args)

    def provision(self, db, user, pw, limit, ext=()):
        self._do("provision", db, user, limit, ext)

    def size_bytes(self, db):
        return self.sizes.get(db, 0)

    def set_mode(self, db, user, mode, limit):
        self._do("mode", db, mode)

    def rotate(self, user, pw):
        self._do("rotate", user)

    def drop(self, db, user):
        self._do("drop", db, user)


class DbServiceApi(PlatformCase):
    def setUp(self):
        super().setUp()
        self.server = FakeServer("x")
        orig = dict(dbservice.ADAPTERS)
        dbservice.ADAPTERS.update(postgres=lambda url: self.server, mysql=lambda url: self.server)
        self.addCleanup(dbservice.ADAPTERS.update, orig)
        self.app.config.update(DBSERVICE_POSTGRES_ADMIN_URL="postgresql://admin:secret@pg.internal:5432/postgres",
                               DBSERVICE_POSTGRES_HOST="codeskys-pg:5432", DBSERVICE_QUOTA_MB=1)

    def env(self, key="DATABASE_URL"):
        rows = self.client.get("/api/projects/web-app/env").get_json()["env"]
        return next((e for e in rows if e["key"] == key), None)

    def test_unconfigured_engines_are_unavailable_not_faked(self):
        self.app.config["DBSERVICE_POSTGRES_ADMIN_URL"] = ""
        self.as_student()
        self.create(deploy=False)
        eng = self.client.get("/api/databases/engines").get_json()["engines"]
        self.assertFalse(eng["postgresql"]["available"])
        self.assertFalse(eng["mysql"]["available"])
        r = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"})
        self.assertEqual(r.status_code, 422)
        self.assertIn("no managed database service", r.get_json()["error"])
        self.assertEqual(self.server.calls, [])

    def test_create_attaches_an_encrypted_env_var_and_shows_the_password_once(self):
        self.as_student()
        self.create(deploy=False)
        r = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"})
        self.assertEqual(r.status_code, 201, r.get_json())
        body = r.get_json()
        url = body["connection_url"]
        self.assertTrue(url.startswith("postgresql://cs_u"))
        self.assertIn("@codeskys-pg:5432/cs_p", url)
        self.assertNotIn("secret", url)                                   # never the admin credentials
        op, db, user, limit, ext = self.server.calls[0]
        self.assertEqual((op, db, user, ext), ("provision", body["database"]["database"], body["database"]["username"], ()))
        listed = self.client.get("/api/projects/web-app/databases").get_json()
        self.assertNotIn(url.split(":")[2].split("@")[0], str(listed))     # password not listed
        env = self.env()
        self.assertTrue(env["is_secret"])
        self.assertIsNone(env["value"])                                   # masked like any secret
        conn = self.app_conn()
        cipher = conn.execute("SELECT value_cipher FROM env_vars WHERE key = 'DATABASE_URL'").fetchone()[0]
        self.assertNotIn("cs_u", cipher)                                  # stored encrypted

    def test_mariadb_is_its_own_engine_on_its_own_server(self):
        dbservice.ADAPTERS["mariadb"] = lambda url: self.server
        self.as_student()
        self.create(deploy=False)
        eng = self.client.get("/api/databases/engines").get_json()["engines"]
        self.assertEqual(eng["mariadb"]["label"], "MariaDB 11.4")
        self.assertFalse(eng["mariadb"]["available"])                     # MySQL being set up does not count
        self.app.config.update(DBSERVICE_MARIADB_ADMIN_URL="mysql://root:secret@172.17.0.1:53307",
                               DBSERVICE_MARIADB_HOST="172.17.0.1:53307")
        r = self.call("post", "/api/projects/web-app/databases", {"engine": "mariadb"})
        self.assertEqual(r.status_code, 201, r.get_json())
        url = r.get_json()["connection_url"]
        self.assertTrue(url.startswith("mysql://cs_u"))
        self.assertIn("@172.17.0.1:53307/cs_p", url)
        self.assertEqual(self.app_conn().execute("SELECT engine FROM managed_databases").fetchone()[0], "mariadb")

    def test_pgvector_needs_the_server_switch(self):
        self.as_student()
        self.create(deploy=False)
        self.assertEqual(self.call("post", "/api/projects/web-app/databases", {"engine": "pgvector"}).status_code, 422)
        self.app.config["DBSERVICE_PGVECTOR"] = True
        r = self.call("post", "/api/projects/web-app/databases", {"engine": "pgvector", "env_key": "VECTOR_DB_URL"})
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertEqual(self.server.calls[-1][-1], ("vector",))

    def test_plan_limit_and_duplicate_variable(self):
        self.as_student()
        self.create(deploy=False)
        self.assertEqual(self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"}).status_code, 201)
        r = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql", "env_key": "OTHER_URL"})
        self.assertEqual(r.status_code, 422)
        self.assertIn("plan allows 1", r.get_json()["error"])
        self.upgrade_student()
        r = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"})
        self.assertIn("already points", r.get_json()["error"])
        for bad in ("bad-name", "DATABASE_URL\n", "X\nINJECTED=1"):
            self.assertEqual(self.call("post", "/api/projects/web-app/databases",
                                       {"engine": "postgresql", "env_key": bad}).status_code, 422, bad)

    def test_other_students_cannot_see_or_touch_the_database(self):
        from kova.db import connect
        from kova.users import create_user
        self.as_student()
        self.create(deploy=False)
        db_id = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"}).get_json()["database"]["id"]
        conn = connect(self.app.config["DATABASE"])
        create_user(conn, "eve@example.test", "Eve", "eve-password-12345", "student")
        conn.close()
        eve = self.app.test_client()
        self.login("eve@example.test", "eve-password-12345", client=eve)
        tok = {"X-CSRF-Token": self.csrf(eve)}
        self.assertEqual(eve.get("/api/projects/web-app/databases").status_code, 404)
        self.assertEqual(eve.post(f"/api/projects/web-app/databases/{db_id}/rotate", headers=tok).status_code, 404)
        self.assertEqual(eve.delete(f"/api/projects/web-app/databases/{db_id}", json={"confirm": "x"}, headers=tok).status_code, 404)
        self.assertEqual(eve.post(f"/api/admin/databases/{db_id}/unsuspend", headers=tok).status_code, 403)

    def test_rotate_updates_the_variable_and_delete_needs_the_name(self):
        self.as_student()
        self.create(deploy=False)
        body = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"}).get_json()
        d = body["database"]
        new = self.call("post", f"/api/projects/web-app/databases/{d['id']}/rotate").get_json()["connection_url"]
        self.assertNotEqual(new, body["connection_url"])
        conn = self.app_conn()
        cipher = conn.execute("SELECT value_cipher FROM env_vars WHERE key = 'DATABASE_URL'").fetchone()[0]
        self.assertEqual(self.app.config["_SECRETS"].decrypt(cipher), new)
        r = self.call("delete", f"/api/projects/web-app/databases/{d['id']}", {"confirm": "wrong"})
        self.assertEqual(r.status_code, 400)
        r = self.call("delete", f"/api/projects/web-app/databases/{d['id']}", {"confirm": d["database"]})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.server.calls[-1], ("drop", d["database"], d["username"]))
        self.assertIsNone(self.env())
        self.assertEqual(self.client.get("/api/projects/web-app/databases").get_json()["databases"], [])

    def test_a_changed_variable_is_left_alone_on_delete(self):
        self.as_student()
        self.create(deploy=False)
        d = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"}).get_json()["database"]
        self.call("post", "/api/projects/web-app/env", {"key": "DATABASE_URL", "value": "postgresql://mine/elsewhere"})
        self.call("delete", f"/api/projects/web-app/databases/{d['id']}", {"confirm": d["database"]})
        self.assertIsNotNone(self.env())

    def test_quota_read_only_then_suspended_and_admin_lift(self):
        from .base import ADMIN
        self.as_student()
        self.create(deploy=False)
        d = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"}).get_json()["database"]
        self.server.sizes[d["database"]] = 1024 * 1024 + 1                    # quota is 1 MB
        r = self.call("post", f"/api/projects/web-app/databases/{d['id']}/usage")
        self.assertEqual(r.get_json()["database"]["status"], "read_only")
        self.server.sizes[d["database"]] = 2 * 1024 * 1024
        self.assertEqual(self.call("post", f"/api/projects/web-app/databases/{d['id']}/usage").get_json()["database"]["status"],
                         "suspended")
        self.server.sizes[d["database"]] = 0
        self.assertEqual(self.call("post", f"/api/projects/web-app/databases/{d['id']}/usage").get_json()["database"]["status"],
                         "suspended")                                         # stays until an admin lifts it
        self.assertEqual([c[2] for c in self.server.calls if c[0] == "mode"], ["read_only", "suspended"])
        notes = self.client.get("/api/notifications").get_json()
        self.assertIn("storage quota", str(notes))
        admin = self.app.test_client()
        self.login(ADMIN[0], ADMIN[2], client=admin)
        r = admin.post(f"/api/admin/databases/{d['id']}/unsuspend", headers={"X-CSRF-Token": self.csrf(admin)})
        self.assertEqual(r.get_json()["status"], "read_only")

    def test_server_errors_do_not_leak_details_to_students(self):
        self.as_student()
        self.create(deploy=False)
        self.server.fail.add("provision")
        r = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"})
        self.assertEqual(r.status_code, 422)
        self.assertNotIn("10.0.0.9", r.get_json()["error"])
        self.assertNotIn("admin", r.get_json()["error"])

    def test_project_delete_drops_databases_and_refuses_when_it_cannot(self):
        self.as_student()
        self.create(deploy=False)
        d = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"}).get_json()["database"]
        self.server.fail.add("drop")
        r = self.call("delete", "/api/projects/web-app", {"confirm": "web-app"})
        self.assertEqual(r.status_code, 503)
        self.assertIn(d["database"], r.get_json()["error"])
        self.server.fail.clear()
        self.assertEqual(self.call("delete", "/api/projects/web-app", {"confirm": "web-app"}).status_code, 200)
        self.assertIn(("drop", d["database"], d["username"]), self.server.calls)

    def test_sweep_measures_usage(self):
        from kova import jobs
        self.as_student()
        self.create(deploy=False)
        d = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"}).get_json()["database"]
        self.server.sizes[d["database"]] = 12345
        jobs.sweep(self.app_conn(), self.app.config)
        row = self.client.get("/api/projects/web-app/databases").get_json()["databases"][0]
        self.assertEqual(row["size_bytes"], 12345)


PG = os.environ.get("KOVA_TEST_PG_ADMIN", "")
MY = os.environ.get("KOVA_TEST_MYSQL_ADMIN", "")


def _pg(url, **kw):
    import psycopg
    return psycopg.connect(url, autocommit=True, connect_timeout=5, **kw)


def _my(url):
    import pymysql
    p = urlsplit(url)
    return pymysql.connect(host=p.hostname, port=p.port, user=p.username, password=p.password,
                           database=p.path.lstrip("/") or None, autocommit=True, connect_timeout=5)


def _local(url, admin):
    """The app-facing URL points at the private host; tests reach the server through the admin's host."""
    a, p = urlsplit(admin), urlsplit(url)
    return p._replace(netloc=f"{p.username}:{p.password}@{a.hostname}:{a.port}").geturl()


class _RealBase(PlatformCase):
    engine = ""

    def two_tenants(self):
        from kova.db import connect
        from kova.users import create_user
        self.as_student()
        self.create(deploy=False)
        a = self.call("post", "/api/projects/web-app/databases", {"engine": self.engine})
        self.assertEqual(a.status_code, 201, a.get_json())
        conn = connect(self.app.config["DATABASE"])
        create_user(conn, "eve@example.test", "Eve", "eve-password-12345", "student")
        conn.close()
        eve = self.app.test_client()
        self.login("eve@example.test", "eve-password-12345", client=eve)
        tok = {"X-CSRF-Token": self.csrf(eve)}
        eve.post("/api/projects", json={"name": "Eve App", "repo_url": "https://github.com/octocat/Hello-World",
                                        "framework": "static", "deploy": False}, headers=tok)
        b = eve.post("/api/projects/eve-app/databases", json={"engine": self.engine}, headers=tok)
        self.assertEqual(b.status_code, 201, b.get_json())
        self.addCleanup(self._cleanup, [a.get_json()["database"], b.get_json()["database"]])
        return a.get_json(), b.get_json(), eve, tok

    def _cleanup(self, rows):
        for d in rows:
            try:
                dbservice.adapter(self.engine, self.app.config).drop(d["database"], d["username"])
            except Exception:   # noqa: BLE001
                pass


@unittest.skipUnless(PG, "set KOVA_TEST_PG_ADMIN to run against a real PostgreSQL")
class RealPostgres(_RealBase):
    engine = "postgresql"

    def setUp(self):
        super().setUp()
        self.app.config.update(DBSERVICE_POSTGRES_ADMIN_URL=PG, DBSERVICE_POSTGRES_HOST="codeskys-pg:5432",
                               DBSERVICE_PGVECTOR=True)

    def test_tenants_are_isolated(self):
        import psycopg
        a, b, _eve, _tok = self.two_tenants()
        ua, ub = _local(a["connection_url"], PG), _local(b["connection_url"], PG)
        with _pg(ua) as c:
            c.execute("CREATE TABLE notes (id serial PRIMARY KEY, body text)")
            c.execute("INSERT INTO notes (body) VALUES ('secret of A')")
            self.assertEqual(c.execute("SELECT body FROM notes").fetchone()[0], "secret of A")
            for stmt in ("CREATE ROLE x", "CREATE DATABASE x", "ALTER ROLE CURRENT_USER SUPERUSER",
                         "COPY notes TO PROGRAM 'id'", "SELECT pg_read_file('/etc/passwd')"):
                with self.subTest(stmt=stmt), self.assertRaises(psycopg.Error):
                    c.execute(stmt)
        # A's login cannot open B's database, the server's own database or the template.
        pa = urlsplit(ua)
        for other in (b["database"]["database"], "postgres", "template1"):
            with self.subTest(db=other), self.assertRaises(psycopg.OperationalError):
                _pg(pa._replace(path="/" + other).geturl()).close()
        with _pg(ub) as c:
            self.assertIsNone(c.execute("SELECT to_regclass('public.notes')").fetchone()[0])   # B sees nothing of A

    def test_pgvector(self):
        self.as_student()
        self.create(deploy=False)
        r = self.call("post", "/api/projects/web-app/databases", {"engine": "pgvector"})
        self.assertEqual(r.status_code, 201, r.get_json())
        self.addCleanup(self._cleanup, [r.get_json()["database"]])
        with _pg(_local(r.get_json()["connection_url"], PG)) as c:
            c.execute("CREATE TABLE items (id int, embedding vector(3))")
            c.execute("INSERT INTO items VALUES (1, '[1,2,3]'), (2, '[9,9,9]')")
            near = c.execute("SELECT id FROM items ORDER BY embedding <-> '[1,2,4]' LIMIT 1").fetchone()[0]
        self.assertEqual(near, 1)

    def test_quota_rotation_and_delete(self):
        import psycopg
        self.as_student()
        self.create(deploy=False)
        r = self.call("post", "/api/projects/web-app/databases", {"engine": "postgresql"}).get_json()
        d, url = r["database"], _local(r["connection_url"], PG)
        self.addCleanup(self._cleanup, [d])
        conn = self.app_conn()
        conn.execute("UPDATE managed_databases SET quota_mb = 1 WHERE id = ?", (d["id"],))   # any database is > 1 MB
        conn.commit()
        state = self.call("post", f"/api/projects/web-app/databases/{d['id']}/usage").get_json()["database"]
        self.assertGreater(state["size_bytes"], 1024 * 1024)
        self.assertEqual(state["status"], "suspended")              # PostgreSQL's empty database is ~7 MB
        with self.assertRaises(psycopg.OperationalError):
            _pg(url).close()                                         # connection limit 0
        conn.execute("UPDATE managed_databases SET quota_mb = 6 WHERE id = ?", (d["id"],))
        conn.commit()
        dbservice.adapter("postgresql", self.app.config).set_mode(d["database"], d["username"], "read_only", 10)
        with _pg(url) as c, self.assertRaises(psycopg.errors.ReadOnlySqlTransaction):
            c.execute("CREATE TABLE t (x int)")
        new = _local(self.call("post", f"/api/projects/web-app/databases/{d['id']}/rotate").get_json()["connection_url"], PG)
        with self.assertRaises(psycopg.OperationalError):
            _pg(url).close()                                         # old password is dead
        _pg(new).close()
        self.assertEqual(self.call("delete", f"/api/projects/web-app/databases/{d['id']}",
                                   {"confirm": d["database"]}).status_code, 200)
        with _pg(PG) as c:
            self.assertIsNone(c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (d["database"],)).fetchone())
            self.assertIsNone(c.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (d["username"],)).fetchone())


@unittest.skipUnless(MY, "set KOVA_TEST_MYSQL_ADMIN to run against a real MySQL/MariaDB")
class RealMysql(_RealBase):
    engine = "mysql"

    def setUp(self):
        super().setUp()
        self.app.config.update(DBSERVICE_MYSQL_ADMIN_URL=MY, DBSERVICE_MYSQL_HOST="codeskys-mysql:3306")

    def test_tenants_are_isolated(self):
        import pymysql
        a, b, _eve, _tok = self.two_tenants()
        ua, ub = _local(a["connection_url"], MY), _local(b["connection_url"], MY)
        with _my(ua) as c, c.cursor() as cur:
            cur.execute("CREATE TABLE notes (id int PRIMARY KEY, body text)")
            cur.execute("INSERT INTO notes VALUES (1, 'secret of A')")
            for stmt in (f"SELECT * FROM `{b['database']['database']}`.notes", "CREATE DATABASE x",
                         "CREATE USER 'x'@'%' IDENTIFIED BY 'x'", "SELECT * FROM mysql.user",
                         "SELECT LOAD_FILE('/etc/passwd') INTO @x", f"GRANT ALL ON *.* TO '{a['database']['username']}'@'%'"):
                with self.subTest(stmt=stmt):
                    try:
                        cur.execute(stmt)
                        if stmt.startswith("SELECT LOAD_FILE"):
                            cur.execute("SELECT @x")
                            self.assertIsNone(cur.fetchone()[0])     # no FILE privilege: NULL, never the file
                        else:
                            self.fail(f"allowed: {stmt}")
                    except pymysql.err.MySQLError:
                        pass
            cur.execute("SHOW DATABASES")
            self.assertNotIn(b["database"]["database"], [r[0] for r in cur.fetchall()])
        pa = urlsplit(ua)
        with self.assertRaises(pymysql.err.MySQLError):
            _my(pa._replace(path="/" + b["database"]["database"]).geturl()).close()
        with _my(ub) as c, c.cursor() as cur:
            cur.execute("SHOW TABLES")
            self.assertEqual(cur.fetchall(), ())

    def test_read_only_still_allows_freeing_space_and_suspend_blocks_login(self):
        import pymysql
        self.as_student()
        self.create(deploy=False)
        r = self.call("post", "/api/projects/web-app/databases", {"engine": "mysql"}).get_json()
        d, url = r["database"], _local(r["connection_url"], MY)
        self.addCleanup(self._cleanup, [d])
        with _my(url) as c, c.cursor() as cur:
            cur.execute("CREATE TABLE t (x int)")
            cur.execute("INSERT INTO t VALUES (1), (2)")
        a = dbservice.adapter("mysql", self.app.config)
        a.set_mode(d["database"], d["username"], "read_only", 10)
        with _my(url) as c, c.cursor() as cur:
            with self.assertRaises(pymysql.err.MySQLError):
                cur.execute("INSERT INTO t VALUES (3)")
            cur.execute("DELETE FROM t WHERE x = 1")                 # space can still be freed
            cur.execute("SELECT COUNT(*) FROM t")
            self.assertEqual(cur.fetchone()[0], 1)
        a.set_mode(d["database"], d["username"], "suspended", 10)
        with self.assertRaises(pymysql.err.MySQLError):
            _my(url).close()
        a.set_mode(d["database"], d["username"], "active", 10)
        new = _local(self.call("post", f"/api/projects/web-app/databases/{d['id']}/rotate").get_json()["connection_url"], MY)
        with self.assertRaises(pymysql.err.MySQLError):
            _my(url).close()
        _my(new).close()
        self.assertEqual(self.call("delete", f"/api/projects/web-app/databases/{d['id']}",
                                   {"confirm": d["database"]}).status_code, 200)
        with _my(MY) as c, c.cursor() as cur:
            cur.execute("SHOW DATABASES LIKE %s", (d["database"],))
            self.assertEqual(cur.fetchall(), ())
