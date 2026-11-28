"""Upgrading a schema-13 database (what production runs, baseline 2026-11-19) to 14 keeps every row working.

Migration 14 is V2's "platform upgrade" migration, renumbered after the live 7-13 when V2 was merged
into the live tree. It is additive only and reuses the live ``projects.source_type`` column.
"""
import os
import shutil
import sqlite3
import tempfile
import unittest

from kova import db as dbmod

LIVE_SCHEMA = 13


class MigrationV14(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "prod.db")

    def _live_database(self):
        conn = dbmod.connect(self.path)
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        for n, script in enumerate(dbmod.MIGRATIONS[:LIVE_SCHEMA], start=1):
            conn.executescript(script)
            conn.execute("INSERT INTO schema_version VALUES (?)", (n,))
        conn.execute("INSERT INTO users (email, name, role, password_hash, created_at) VALUES "
                     "('a@x.test','A','student','h','2026-01-01')")
        conn.execute("INSERT INTO projects (owner_id, name, slug, repo_url, hook_token, created_at, updated_at) "
                     "VALUES (1,'P','p','https://github.com/a/b','t','2026-01-01','2026-01-01')")
        conn.execute("INSERT INTO projects (owner_id, name, slug, repo_url, hook_token, created_at, updated_at, "
                     "source_type) VALUES (1,'Z','z','','t2','2026-01-01','2026-01-01','upload')")
        conn.execute("INSERT INTO deployments (project_id, number, status, branch, created_at, provider) "
                     "VALUES (1,1,'ready','main','2026-01-01','coolify')")
        conn.execute("INSERT INTO deployments (project_id, number, status, branch, created_at, provider, source_dir) "
                     "VALUES (2,1,'ready','main','2026-01-01','static','2/2')")
        conn.execute("INSERT INTO deploy_logs (deployment_id, ts, line) VALUES (1,'2026-01-01','hello')")
        conn.execute("INSERT INTO api_tokens (user_id, name, prefix, token_hash, created_at) "
                     "VALUES (1,'ci','kova_abc','hash','2026-01-01')")
        conn.execute("INSERT INTO payments (ref, user_id, plan, grants_plan, period_days, amount, currency, mode, "
                     "razorpay_order_id, created_at, updated_at) VALUES ('r',1,'student','pro',180,50000,'INR','test',"
                     "'order_1','2026-01-01','2026-01-01')")
        conn.commit()
        conn.close()

    def test_live_data_survives_and_defaults_are_backward_compatible(self):
        self._live_database()
        self.assertGreaterEqual(len(dbmod.MIGRATIONS), 14)
        self.assertEqual(dbmod.migrate(self.path), len(dbmod.MIGRATIONS))
        self.assertEqual(dbmod.migrate(self.path), len(dbmod.MIGRATIONS))     # idempotent
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        git, upload = c.execute("SELECT * FROM projects ORDER BY id").fetchall()
        self.assertEqual((git["source_type"], git["spa_fallback"], git["repo_url"]), ("git", 1, "https://github.com/a/b"))
        self.assertEqual(upload["source_type"], "upload")
        self.assertNotIn("source", git.keys())                  # V2's duplicate column is not added
        d1, d2 = c.execute("SELECT * FROM deployments ORDER BY id").fetchall()
        self.assertEqual((d1["status"], d1["provider"], d1["artifact_digest"], d1["config_snapshot"]),
                         ("ready", "coolify", "", ""))
        self.assertEqual((d2["provider"], d2["source_dir"], d2["artifact_digest"]), ("static", "2/2", ""))
        self.assertEqual(c.execute("SELECT line FROM deploy_logs").fetchone()[0], "hello")
        self.assertEqual(c.execute("SELECT scope FROM api_tokens").fetchone()[0], "full")    # unchanged power
        self.assertEqual(c.execute("SELECT amount FROM payments").fetchone()[0], 50000)       # billing untouched
        self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])
        for table in ("outgoing_webhooks", "outgoing_deliveries", "metrics_samples"):
            c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        c.close()

    def test_live_migrations_keep_their_numbers(self):
        """Production records migrations by number: 1-13 must be the exact scripts it already ran."""
        self.assertIn("source_type", dbmod.MIGRATIONS[6])          # 7: direct file upload (live)
        self.assertIn("browser", dbmod.MIGRATIONS[12].lower())     # 13: one account per browser (live)
        self.assertIn("outgoing_webhooks", dbmod.MIGRATIONS[13])   # 14: V2
        for script in dbmod.MIGRATIONS[:LIVE_SCHEMA]:
            self.assertNotIn("outgoing_webhooks", script)


if __name__ == "__main__":
    unittest.main()
