"""Upgrading a schema-6 database (what production runs today) to schema 7 keeps every row working."""
import os
import shutil
import sqlite3
import tempfile
import unittest

from kova import db as dbmod


class MigrationV7(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "prod.db")

    def test_v6_data_survives_and_defaults_are_backward_compatible(self):
        conn = dbmod.connect(self.path)
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        for n, script in enumerate(dbmod.MIGRATIONS[:6], start=1):
            conn.executescript(script)
            conn.execute("INSERT INTO schema_version VALUES (?)", (n,))
        conn.execute("INSERT INTO users (email, name, role, password_hash, created_at) VALUES "
                     "('a@x.test','A','student','h','2026-01-01')")
        conn.execute("INSERT INTO projects (owner_id, name, slug, repo_url, hook_token, created_at, updated_at) "
                     "VALUES (1,'P','p','https://github.com/a/b','t','2026-01-01','2026-01-01')")
        conn.execute("INSERT INTO deployments (project_id, number, status, branch, created_at, provider) "
                     "VALUES (1,1,'ready','main','2026-01-01','coolify')")
        conn.execute("INSERT INTO deploy_logs (deployment_id, ts, line) VALUES (1,'2026-01-01','hello')")
        conn.execute("INSERT INTO api_tokens (user_id, name, prefix, token_hash, created_at) "
                     "VALUES (1,'ci','kova_abc','hash','2026-01-01')")
        conn.execute("INSERT INTO payments (ref, user_id, plan, grants_plan, period_days, amount, currency, mode, "
                     "razorpay_order_id, created_at, updated_at) VALUES ('r',1,'student','pro',180,50000,'INR','test',"
                     "'order_1','2026-01-01','2026-01-01')")
        conn.commit()
        conn.close()

        self.assertEqual(dbmod.migrate(self.path), len(dbmod.MIGRATIONS))
        self.assertEqual(dbmod.migrate(self.path), len(dbmod.MIGRATIONS))     # idempotent
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        p = c.execute("SELECT * FROM projects").fetchone()
        self.assertEqual((p["source"], p["spa_fallback"], p["repo_url"]), ("git", 1, "https://github.com/a/b"))
        d = c.execute("SELECT * FROM deployments").fetchone()
        self.assertEqual((d["status"], d["provider"], d["artifact_digest"], d["config_snapshot"]),
                         ("ready", "coolify", "", ""))
        self.assertEqual(c.execute("SELECT line FROM deploy_logs").fetchone()[0], "hello")
        self.assertEqual(c.execute("SELECT scope FROM api_tokens").fetchone()[0], "full")    # unchanged power
        self.assertEqual(c.execute("SELECT amount FROM payments").fetchone()[0], 50000)       # billing untouched
        self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])
        for table in ("outgoing_webhooks", "outgoing_deliveries", "metrics_samples"):
            c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        c.close()
