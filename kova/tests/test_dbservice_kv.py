"""Managed Redis and MongoDB on shared servers: API wiring, migration 18, and real-server isolation.

Real-server tests run when test servers are given (skipped otherwise):
  KOVA_TEST_REDIS_ADMIN=redis://default:pw@127.0.0.1:56379/0
  KOVA_TEST_MONGO_ADMIN=mongodb://root:pw@127.0.0.1:57017/?authSource=admin
"""
import os
import sqlite3
import tempfile
import unittest
from urllib.parse import urlsplit

from kova import dbservice
from kova.db import MIGRATIONS

from .test_dbservice import _RealBase
from .test_platform import PlatformCase

RD = os.environ.get("KOVA_TEST_REDIS_ADMIN", "")
MG = os.environ.get("KOVA_TEST_MONGO_ADMIN", "")


def _local(url, admin):
    a, p = urlsplit(admin), urlsplit(url)
    return p._replace(netloc=f"{p.username}:{p.password}@{a.hostname}:{a.port}").geturl()


class Migration18(unittest.TestCase):
    def test_rows_survive_the_engine_check_rebuild(self):
        path = os.path.join(tempfile.mkdtemp(), "m.db")
        conn = sqlite3.connect(path)
        for script in MIGRATIONS[:17]:
            conn.executescript(script)
        conn.execute("INSERT INTO users (id, email, name, password_hash, role, created_at) VALUES "
                     "(1, 'a@x.test', 'A', 'x', 'student', 'now')")
        conn.execute("INSERT INTO projects (id, owner_id, name, slug, repo_url, framework, hook_token, created_at, updated_at) "
                     "VALUES (1, 1, 'P', 'p', 'https://github.com/a/b', 'react', 'h', 'now', 'now')")
        conn.execute("INSERT INTO managed_databases (id, project_id, engine, db_name, username, password_cipher, host, "
                     "port, quota_mb, created_at, updated_at) VALUES (7, 1, 'mysql', 'cs_p1_aaaaaa', 'cs_u1_aaaaaa', 'c', "
                     "'h', 3306, 256, 'now', 'now')")
        conn.commit()
        conn.executescript(MIGRATIONS[17])
        row = conn.execute("SELECT id, engine, db_name FROM managed_databases").fetchone()
        self.assertEqual(row, (7, "mysql", "cs_p1_aaaaaa"))
        conn.execute("INSERT INTO managed_databases (project_id, engine, db_name, username, password_cipher, host, port, "
                     "quota_mb, created_at, updated_at) VALUES (1, 'redis', 'cs_p1_bbbbbb', 'cs_u1_bbbbbb', 'c', 'h', 6379, "
                     "64, 'now', 'now')")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO managed_databases (project_id, engine, db_name, username, password_cipher, host, "
                         "port, quota_mb, created_at, updated_at) VALUES (1, 'oracle', 'cs_p1_c', 'cs_u1_c', 'c', 'h', 1, "
                         "1, 'now', 'now')")
        conn.close()


class KvApi(PlatformCase):
    def test_engines_are_unavailable_without_a_server_and_default_variables(self):
        self.as_student()
        self.create(deploy=False)
        engines = self.client.get("/api/projects/web-app/databases").get_json()["engines"]
        self.assertFalse(engines["redis"]["available"])
        self.assertFalse(engines["mongodb"]["available"])
        self.assertEqual(self.call("post", "/api/projects/web-app/databases", {"engine": "redis"}).status_code, 422)


@unittest.skipUnless(RD, "set KOVA_TEST_REDIS_ADMIN to run against a real Redis 7")
class RealRedis(_RealBase):
    engine = "redis"

    def setUp(self):
        super().setUp()
        self.app.config.update(DBSERVICE_REDIS_ADMIN_URL=RD, DBSERVICE_REDIS_HOST="codeskys-redis:6379")

    def r(self, url):
        import redis
        return redis.Redis.from_url(_local(url, RD), socket_timeout=5)

    def test_tenants_are_isolated_by_acl(self):
        import redis
        a, b, _eve, _tok = self.two_tenants()
        pa, pb = a["database"]["key_prefix"], b["database"]["key_prefix"]
        self.assertTrue(a["connection_url"].startswith("redis://cs_u"))
        env = {e["key"]: e for e in self.client.get("/api/projects/web-app/env").get_json()["env"]}
        self.assertIn("REDIS_URL", env)
        self.assertEqual(env["REDIS_KEY_PREFIX"]["value"], pa)
        ra, rb = self.r(a["connection_url"]), self.r(b["connection_url"])
        ra.set(pa + "secret", "of A")
        ra.lpush(pa + "queue", "job1")
        self.assertEqual(ra.get(pa + "secret"), b"of A")
        rb.set(pb + "x", "1")
        # A cannot touch B's keys, unprefixed keys, or anything that reaches across the keyspace.
        for cmd in (("GET", pb + "x"), ("SET", "plain", "1"), ("DEL", pb + "x"), ("KEYS", "*"), ("SCAN", "0"),
                    ("RANDOMKEY",), ("FLUSHALL",), ("FLUSHDB",), ("SELECT", "1"), ("CONFIG", "GET", "*"),
                    ("INFO",), ("CLIENT", "LIST"), ("ACL", "LIST"), ("PUBSUB", "CHANNELS"), ("DBSIZE",),
                    ("FUNCTION", "LIST"), ("DEBUG", "SLEEP", "0"), ("MONITOR",), ("PUBLISH", pb + "chan", "x"),
                    ("EVAL", "return redis.call('GET', KEYS[1])", "1", pb + "x"),
                    ("EVAL", "return redis.call('GET', ARGV[1])", "0", pb + "x")):
            with self.subTest(cmd=cmd), self.assertRaises(redis.ResponseError):
                ra.execute_command(*cmd)
        ra.publish(pa + "chan", "ok")                       # own channel works
        self.assertEqual(ra.execute_command("EVAL", "return redis.call('GET', KEYS[1])", "1", pa + "secret"), b"of A")
        self.assertEqual(rb.get(pb + "x"), b"1")

    def test_quota_rotation_and_delete(self):
        import redis
        self.as_student()
        self.create(deploy=False)
        made = self.call("post", "/api/projects/web-app/databases", {"engine": "redis"}).get_json()
        d, url = made["database"], made["connection_url"]
        self.addCleanup(self._cleanup, [d])
        r = self.r(url)
        r.set(d["key_prefix"] + "big", "x" * (300 * 1024))
        conn = self.app_conn()
        conn.execute("UPDATE managed_databases SET quota_mb = 1 WHERE id = ?", (d["id"],))
        conn.commit()
        self.assertEqual(self.call("post", f"/api/projects/web-app/databases/{d['id']}/usage").get_json()["database"]
                         ["status"], "active")
        r = self.r(url)
        r.set(d["key_prefix"] + "big2", "x" * (900 * 1024))
        state = self.call("post", f"/api/projects/web-app/databases/{d['id']}/usage").get_json()["database"]
        self.assertGreater(state["size_bytes"], 1024 * 1024)
        self.assertEqual(state["status"], "read_only")
        r = self.r(url)
        self.assertEqual(len(r.get(d["key_prefix"] + "big")), 300 * 1024)          # reads still work
        with self.assertRaises(redis.ResponseError):
            r.set(d["key_prefix"] + "more", "x")                                      # writes do not
        r.delete(d["key_prefix"] + "big2")                                            # freeing space does
        hist = self.client.get(f"/api/projects/web-app/databases/{d['id']}/history").get_json()["history"]
        self.assertEqual(len(hist), 2)
        new = self.call("post", f"/api/projects/web-app/databases/{d['id']}/rotate").get_json()["connection_url"]
        with self.assertRaises(redis.AuthenticationError):
            self.r(url).ping()
        self.assertTrue(self.r(new).ping())
        self.assertEqual(self.call("delete", f"/api/projects/web-app/databases/{d['id']}",
                                   {"confirm": d["database"]}).status_code, 200)
        admin = redis.Redis.from_url(RD)
        self.assertIsNone(admin.execute_command("ACL", "GETUSER", d["username"]))
        self.assertEqual(list(admin.scan_iter(match=d["key_prefix"] + "*")), [])
        env = {e["key"] for e in self.client.get("/api/projects/web-app/env").get_json()["env"]}
        self.assertFalse({"REDIS_URL", "REDIS_KEY_PREFIX"} & env)

    def test_suspended_user_is_switched_off(self):
        import redis
        self.as_student()
        self.create(deploy=False)
        made = self.call("post", "/api/projects/web-app/databases", {"engine": "redis"}).get_json()
        self.addCleanup(self._cleanup, [made["database"]])
        d = made["database"]
        dbservice.adapter("redis", self.app.config).set_mode(d["database"], d["username"], "suspended", 10)
        with self.assertRaises((redis.AuthenticationError, redis.ResponseError)):
            self.r(made["connection_url"]).ping()
        dbservice.adapter("redis", self.app.config).set_mode(d["database"], d["username"], "active", 10)
        self.assertTrue(self.r(made["connection_url"]).ping())


@unittest.skipUnless(MG, "set KOVA_TEST_MONGO_ADMIN to run against a real MongoDB")
class RealMongo(_RealBase):
    engine = "mongodb"

    def setUp(self):
        super().setUp()
        self.app.config.update(DBSERVICE_MONGO_ADMIN_URL=MG, DBSERVICE_MONGO_HOST="codeskys-mongo:27017")

    def m(self, url):
        import pymongo
        return pymongo.MongoClient(_local(url, MG), serverSelectionTimeoutMS=5000)

    def test_tenants_are_isolated(self):
        from pymongo.errors import OperationFailure
        a, b, _eve, _tok = self.two_tenants()
        da, db_ = a["database"]["database"], b["database"]["database"]
        self.assertIn(f"/{da}?authSource={da}", a["connection_url"])
        env = {e["key"] for e in self.client.get("/api/projects/web-app/env").get_json()["env"]}
        self.assertIn("MONGODB_URI", env)
        with self.m(a["connection_url"]) as ca, self.m(b["connection_url"]) as cb:
            ca[da].notes.insert_one({"body": "secret of A"})
            cb[db_].notes.insert_one({"body": "B"})
            self.assertEqual(ca[da].notes.find_one()["body"], "secret of A")
            self.assertEqual(ca.list_database_names(), [da])                # cannot even see B
            for action in (lambda: ca[db_].notes.find_one(), lambda: ca[db_].notes.insert_one({}),
                           lambda: ca.admin.command("listUsers"), lambda: ca[da].command("createUser", "x", pwd="y", roles=[]),
                           lambda: ca.admin.command("shutdown"), lambda: ca["admin"].system.users.find_one(),
                           lambda: ca[da].command("grantRolesToUser", a["database"]["username"], roles=["root"])):
                with self.subTest(action=action), self.assertRaises(OperationFailure):
                    action()
            self.assertIsNone(cb[db_].notes.find_one({"body": "secret of A"}))

    def test_quota_rotation_and_delete(self):
        import pymongo
        from pymongo.errors import OperationFailure
        self.as_student()
        self.create(deploy=False)
        made = self.call("post", "/api/projects/web-app/databases", {"engine": "mongodb"}).get_json()
        d, url = made["database"], made["connection_url"]
        self.addCleanup(self._cleanup, [d])
        with self.m(url) as c:
            c[d["database"]].blobs.insert_many([{"b": "x" * 100_000} for _ in range(30)])
        conn = self.app_conn()
        conn.execute("UPDATE managed_databases SET quota_mb = 2 WHERE id = ?", (d["id"],))
        conn.commit()
        state = self.call("post", f"/api/projects/web-app/databases/{d['id']}/usage").get_json()["database"]
        self.assertGreater(state["size_bytes"], 0)
        dbservice.adapter("mongodb", self.app.config).set_mode(d["database"], d["username"], "read_only", 10)
        with self.m(url) as c:
            self.assertEqual(c[d["database"]].blobs.count_documents({}), 30)
            with self.assertRaises(OperationFailure):
                c[d["database"]].blobs.insert_one({"b": 1})
            c[d["database"]].blobs.drop()                               # dbAdmin keeps freeing space possible
        dbservice.adapter("mongodb", self.app.config).set_mode(d["database"], d["username"], "suspended", 10)
        with self.m(url) as c, self.assertRaises(OperationFailure):
            c[d["database"]].blobs.find_one()
        dbservice.adapter("mongodb", self.app.config).set_mode(d["database"], d["username"], "active", 10)
        new = self.call("post", f"/api/projects/web-app/databases/{d['id']}/rotate").get_json()["connection_url"]
        with self.m(url) as c, self.assertRaises(OperationFailure):
            c[d["database"]].command("ping")
            c[d["database"]].blobs.find_one()
        with self.m(new) as c:
            c[d["database"]].blobs.insert_one({"ok": 1})
        self.assertEqual(self.call("delete", f"/api/projects/web-app/databases/{d['id']}",
                                   {"confirm": d["database"]}).status_code, 200)
        with pymongo.MongoClient(MG) as admin:
            self.assertNotIn(d["database"], admin.list_database_names())
            self.assertEqual(admin[d["database"]].command("usersInfo")["users"], [])
