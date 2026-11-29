"""Encrypted database backups (infra/dbservice/backup.py) against real servers in Docker.

Runs when the test servers and their containers are given, e.g.:
  KOVA_TEST_PG_ADMIN=postgresql://postgres:pw@127.0.0.1:55432/postgres  KOVA_TEST_PG_CONTAINER=codeskys-dbtest-pg
  KOVA_TEST_MYSQL_ADMIN=mysql://root:pw@127.0.0.1:53306                 KOVA_TEST_MYSQL_CONTAINER=codeskys-dbtest-my
"""
import importlib.util
import json
import os
import secrets
import shutil
import tempfile
import unittest
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from kova.dbservice import MysqlAdmin, PostgresAdmin

ROOT = Path(__file__).resolve().parents[1]
PG, PGC = os.environ.get("KOVA_TEST_PG_ADMIN", ""), os.environ.get("KOVA_TEST_PG_CONTAINER", "")
MY, MYC = os.environ.get("KOVA_TEST_MYSQL_ADMIN", ""), os.environ.get("KOVA_TEST_MYSQL_CONTAINER", "")


def load_backup_module(tmp, container_env):
    os.environ.update(container_env)
    os.environ["CODESKYS_BACKUP_DIR"] = str(Path(tmp) / "backups")
    os.environ["CODESKYS_BACKUP_KEY_FILE"] = str(Path(tmp) / "key")
    Path(tmp, "key").write_bytes(Fernet.generate_key())
    spec = importlib.util.spec_from_file_location("cs_backup", ROOT / "infra" / "dbservice" / "backup.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Backups:
    engine = ""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        tag = secrets.token_hex(3)
        self.db, self.user, self.pw = f"cs_p7_{tag}", f"cs_u7_{tag}", "pw" + tag
        self.admin.provision(self.db, self.user, self.pw, 5)
        self.addCleanup(self.admin.drop, self.db, self.user)
        self.fill(["alpha", "beta", "gamma"])

    def test_backup_verify_restore_and_retention(self):
        b = self.mod
        path = b.backup(self.mod_engine, self.db, keep=2)
        entry = json.loads((path.parent / "manifest.json").read_text())[path.name]
        self.assertEqual(sum(int(v) for v in entry["rows"].values()), 3)
        self.assertNotIn(b"alpha", path.read_bytes())                     # encrypted at rest
        self.assertTrue(b.verify(path)["ok"])
        self.wipe()                                                       # data loss
        self.assertEqual(self.count(), 0)
        b.restore(path, self.db)
        self.assertEqual(self.count(), 3)
        p2, p3 = b.backup(self.mod_engine, self.db, keep=2), b.backup(self.mod_engine, self.db, keep=2)
        self.assertFalse(path.exists())                                   # only the newest two are kept
        self.assertTrue(p2.exists() and p3.exists())

    def test_tampering_and_a_wrong_key_are_detected(self):
        b = self.mod
        path = b.backup(self.mod_engine, self.db, keep=3)
        blob = bytearray(path.read_bytes())
        blob[100] ^= 1
        path.write_bytes(bytes(blob))
        with self.assertRaises(SystemExit) as cm:
            b.verify(path)
        self.assertIn("checksum mismatch", str(cm.exception))
        good = b.backup(self.mod_engine, self.db, keep=3)
        Path(os.environ["CODESKYS_BACKUP_KEY_FILE"]).write_bytes(Fernet.generate_key())
        with self.assertRaises(InvalidToken):
            b.verify(good)

    def test_only_managed_names_are_accepted(self):
        for bad in ("postgres", "mysql", "x; drop database y", "../etc", "cs_p1_abcd\n"):
            with self.subTest(name=bad), self.assertRaises(SystemExit):
                self.mod.backup(self.mod_engine, bad, keep=1)


@unittest.skipUnless(PG and PGC, "set KOVA_TEST_PG_ADMIN and KOVA_TEST_PG_CONTAINER")
class PostgresBackups(_Backups, unittest.TestCase):
    mod_engine = "postgres"

    def setUp(self):
        self.admin = PostgresAdmin(PG)
        super().setUp()
        self.mod = load_backup_module(self.tmp, {"CODESKYS_PG_CONTAINER": PGC})

    def _c(self):
        import psycopg
        from urllib.parse import urlsplit
        a = urlsplit(PG)
        return psycopg.connect(f"postgresql://{self.user}:{self.pw}@{a.hostname}:{a.port}/{self.db}", autocommit=True)

    def fill(self, rows):
        with self._c() as c:
            c.execute("CREATE TABLE notes (body text)")
            for r in rows:
                c.execute("INSERT INTO notes VALUES (%s)", (r,))

    def wipe(self):
        with self._c() as c:
            c.execute("DELETE FROM notes")

    def count(self):
        with self._c() as c:
            return c.execute("SELECT COUNT(*) FROM notes").fetchone()[0]


@unittest.skipUnless(MY and MYC, "set KOVA_TEST_MYSQL_ADMIN and KOVA_TEST_MYSQL_CONTAINER")
class MysqlBackups(_Backups, unittest.TestCase):
    mod_engine = "mysql"

    def setUp(self):
        self.admin = MysqlAdmin(MY)
        super().setUp()
        self.mod = load_backup_module(self.tmp, {"CODESKYS_MYSQL_CONTAINER": MYC})

    def _c(self):
        import pymysql
        from urllib.parse import urlsplit
        a = urlsplit(MY)
        return pymysql.connect(host=a.hostname, port=a.port, user=self.user, password=self.pw, database=self.db,
                               autocommit=True)

    def fill(self, rows):
        with self._c() as c, c.cursor() as cur:
            cur.execute("CREATE TABLE notes (body text)")
            for r in rows:
                cur.execute("INSERT INTO notes VALUES (%s)", (r,))

    def wipe(self):
        with self._c() as c, c.cursor() as cur:
            cur.execute("DELETE FROM notes")

    def count(self):
        with self._c() as c, c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM notes")
            return cur.fetchone()[0]


RD, RDC = os.environ.get("KOVA_TEST_REDIS_ADMIN", ""), os.environ.get("KOVA_TEST_REDIS_CONTAINER", "")
MG, MGC = os.environ.get("KOVA_TEST_MONGO_ADMIN", ""), os.environ.get("KOVA_TEST_MONGO_CONTAINER", "")


@unittest.skipUnless(MG and MGC, "set KOVA_TEST_MONGO_ADMIN and KOVA_TEST_MONGO_CONTAINER")
class MongoBackups(_Backups, unittest.TestCase):
    mod_engine = "mongo"

    def setUp(self):
        from kova.dbservice import MongoAdmin
        self.admin = MongoAdmin(MG)
        super().setUp()
        self.mod = load_backup_module(self.tmp, {"CODESKYS_MONGO_CONTAINER": MGC})

    def _c(self):
        import pymongo
        from urllib.parse import urlsplit
        a = urlsplit(MG)
        return pymongo.MongoClient(f"mongodb://{self.user}:{self.pw}@{a.hostname}:{a.port}/{self.db}?authSource={self.db}",
                                   serverSelectionTimeoutMS=5000)

    def fill(self, rows):
        with self._c() as c:
            c[self.db].notes.insert_many([{"body": r} for r in rows])

    def wipe(self):
        with self._c() as c:
            c[self.db].notes.delete_many({})

    def count(self):
        with self._c() as c:
            return c[self.db].notes.count_documents({})


@unittest.skipUnless(RD and RDC, "set KOVA_TEST_REDIS_ADMIN and KOVA_TEST_REDIS_CONTAINER")
class RedisBackups(_Backups, unittest.TestCase):
    mod_engine = "redis"

    def setUp(self):
        from kova.dbservice import RedisAdmin
        self.admin = RedisAdmin(RD)
        super().setUp()
        self.mod = load_backup_module(self.tmp, {"CODESKYS_REDIS_CONTAINER": RDC, "CODESKYS_REDIS_ADMIN_URL": RD})

    def _c(self):
        import redis
        from urllib.parse import urlsplit
        a = urlsplit(RD)
        return redis.Redis(host=a.hostname, port=a.port, username=self.user, password=self.pw)

    def fill(self, rows):
        c = self._c()
        for i, r in enumerate(rows):
            c.set(f"{self.db}:note:{i}", r)
        c.expire(f"{self.db}:note:0", 3600)

    def wipe(self):
        c = self._c()
        for k in [f"{self.db}:note:{i}" for i in range(3)]:        # the tenant cannot SCAN
            c.delete(k)

    def count(self):
        c = self._c()
        return sum(1 for i in range(3) if c.exists(f"{self.db}:note:{i}"))

    def test_ttl_survives_restore(self):
        path = self.mod.backup("redis", self.db, keep=1)
        self.wipe()
        self.mod.restore(path, self.db)
        self.assertGreater(self._c().ttl(f"{self.db}:note:0"), 3000)
        self.assertEqual(self._c().ttl(f"{self.db}:note:1"), -1)


@unittest.skipUnless(PG and PGC and RD and RDC, "set the PostgreSQL and Redis test servers")
class ScheduledRun(unittest.TestCase):
    def test_backs_up_and_verifies_every_managed_database_and_reports(self):
        from kova.dbservice import RedisAdmin
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        mod = load_backup_module(tmp, {"CODESKYS_PG_CONTAINER": PGC, "CODESKYS_REDIS_CONTAINER": RDC,
                                       "CODESKYS_REDIS_ADMIN_URL": RD,
                                       "CODESKYS_BACKUP_OFFSITE": f'python -c "open(r\'{tmp}/offsite\', \'w\').write(\'1\')"'})
        tag = secrets.token_hex(3)
        pg, rd = PostgresAdmin(PG), RedisAdmin(RD)
        pg.provision(f"cs_p8_{tag}", f"cs_u8_{tag}", "pw" + tag, 5)
        self.addCleanup(pg.drop, f"cs_p8_{tag}", f"cs_u8_{tag}")
        rd.provision(f"cs_p8_{tag}", f"cs_u8_{tag}", "pw" + tag, 5)
        self.addCleanup(rd.drop, f"cs_p8_{tag}", f"cs_u8_{tag}")
        import redis
        redis.Redis.from_url(RD).set(f"cs_p8_{tag}:k", "v")
        status = mod.scheduled(["postgres", "redis"], keep=2)
        mine = [r for r in status["results"] if r["db"] == f"cs_p8_{tag}"]
        self.assertEqual(sorted(r["engine"] for r in mine), ["postgres", "redis"])
        self.assertTrue(all(r["ok"] for r in mine), mine)
        self.assertEqual(status["offsite"], "ok" if status["ok"] else None)
        self.assertTrue(json.loads((Path(tmp) / "backups" / "status.json").read_text())["finished_at"])
        # An engine whose server is unreachable is reported, not fatal.
        mod.CONTAINERS["mysql"] = "codeskys-no-such-container"
        status = mod.scheduled(["mysql"], keep=1)
        self.assertFalse(status["ok"])
        self.assertIsNone(status["results"][0]["db"])
