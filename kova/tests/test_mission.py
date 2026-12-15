"""Mission Control (kova/mission.py) and the local-mode monitoring fixes it relies on."""
import os
import unittest
from unittest import mock

from kova import monitor, sysmetrics
from .base import ADMIN
from .test_platform import PlatformCase


class MissionControlTests(PlatformCase):
    def setUp(self):
        super().setUp()
        self.as_student()
        self.upgrade_student()
        r = self.create(name="Student App")
        self.slug = r.get_json()["project"]["slug"]
        self.dep = self.wait(r.get_json()["deployment_id"])

    def snapshot(self, **args):
        r = self.client.get("/api/mission-control", query_string=args)
        self.assertEqual(r.status_code, 200, r.get_json())
        return r.get_json()

    def test_student_sees_only_their_fleet_and_no_platform_internals(self):
        conn = self.app_conn()
        other = conn.execute("INSERT INTO projects (owner_id, name, slug, repo_url, branch, framework, hook_token, "
                             "created_at, updated_at) VALUES (?, 'Admin App', 'admin-app', 'https://github.com/a/b', "
                             "'main', 'static', 'h', '2026-01-01', '2026-01-01')", (self.admin_id,)).lastrowid
        conn.execute("INSERT INTO monitor_alerts (project_id, kind, subject, state, detail, opened_at) "
                     "VALUES (?, 'down', 'site', 'open', 'x', '2026-12-01T00:00:00+00:00')", (other,))
        conn.commit()
        d = self.snapshot()
        self.assertEqual([f["slug"] for f in d["fleet"]], [self.slug])
        self.assertEqual(d["alerts"], [])
        for key in ("engine", "host", "security", "jobs"):
            self.assertNotIn(key, d)
        self.assertEqual(d["scope"], "mine")

    def test_unmeasured_values_are_none_not_invented(self):
        d = self.snapshot()
        app = d["fleet"][0]
        self.assertIsNone(app["metrics"])          # no container sample was ever recorded
        self.assertIsNone(app["check"])
        self.assertIsNone(app["uptime_24h"])
        self.assertEqual(d["summary"]["deploys_7d"], 1)
        self.assertEqual(d["recent"][0]["status"], self.dep["status"])

    def test_measured_sample_is_reported_as_recorded(self):
        conn = self.app_conn()
        pid = conn.execute("SELECT id FROM projects WHERE slug = ?", (self.slug,)).fetchone()["id"]
        conn.execute("INSERT INTO app_metrics (project_id, ts, cpu_pct, mem_bytes, mem_limit, net_rx, net_tx, blk_read, "
                     "blk_write, containers, pids) VALUES (?, '2026-12-15T00:00:00+00:00', 1.5, 1000, 2000, 0, 0, 0, 0, 1, 3)",
                     (pid,))
        conn.execute("INSERT INTO uptime_checks (project_id, ts, ok, status_code, latency_ms, error) "
                     "VALUES (?, '2099-01-01T00:00:00+00:00', 1, 200, 12, '')", (pid,))
        conn.commit()
        app = self.snapshot()["fleet"][0]
        self.assertEqual(app["metrics"]["cpu_pct"], 1.5)
        self.assertEqual(app["metrics"]["pids"], 3)
        self.assertEqual(app["check"]["latency_ms"], 12)

    def test_admin_sees_platform_scope(self):
        self.client.post("/api/auth/logout", headers={"X-CSRF-Token": self.csrf()})
        self.login(ADMIN[0], ADMIN[2])
        d = self.snapshot()
        self.assertEqual(d["scope"], "platform")
        self.assertIn(self.slug, [f["slug"] for f in d["fleet"]])
        self.assertIn("host", d)
        self.assertIn("security", d)

    def test_acknowledge_is_scoped(self):
        conn = self.app_conn()
        pid = conn.execute("SELECT id FROM projects WHERE slug = ?", (self.slug,)).fetchone()["id"]
        mine = conn.execute("INSERT INTO monitor_alerts (project_id, kind, subject, state, detail, opened_at) "
                            "VALUES (?, 'down', 'site', 'open', 'x', '2026-12-01T00:00:00+00:00')", (pid,)).lastrowid
        platform = conn.execute("INSERT INTO monitor_alerts (project_id, kind, subject, state, detail, opened_at) "
                                "VALUES (NULL, 'component', 'engine', 'open', 'x', '2026-12-01T00:00:00+00:00')").lastrowid
        conn.commit()
        self.assertEqual(self.call("post", f"/api/mission-control/alerts/{platform}/acknowledge").status_code, 404)
        self.assertEqual(self.call("post", f"/api/mission-control/alerts/{mine}/acknowledge").status_code, 200)
        self.assertEqual(conn.execute("SELECT state FROM monitor_alerts WHERE id = ?", (mine,)).fetchone()[0], "closed")


class LocalMonitoringTests(unittest.TestCase):
    def test_local_app_urls_only_inside_the_port_range(self):
        cfg = {"LOCAL_DOCKER": True, "LOCAL_DOCKER_PORT_BASE": 20000}
        self.assertTrue(monitor._local_app_url(cfg, "http://127.0.0.1:20005"))
        for url in ("http://127.0.0.1:5000/", "http://127.0.0.1:19999", "http://10.0.0.5:20005",
                    "http://localhost:20005", "https://127.0.0.1:20005", "http://u:p@127.0.0.1:20005",
                    "http://127.0.0.1:99999"):
            self.assertFalse(monitor._local_app_url(cfg, url), url)
        self.assertFalse(monitor._local_app_url({"LOCAL_DOCKER": False}, "http://127.0.0.1:20005"))
        own = dict(cfg, PUBLIC_URL="http://127.0.0.1:5000")
        self.assertTrue(monitor._local_app_url(own, "http://127.0.0.1:5000/live/site-a/"))
        self.assertFalse(monitor._local_app_url(own, "http://127.0.0.1:5000/api/admin/users"))
        self.assertFalse(monitor._local_app_url(dict(cfg, PUBLIC_URL="https://codeskys.com"), "https://codeskys.com/live/x/"))

    def test_local_engine_component_asks_docker(self):
        from kova.db import connect
        import tempfile, shutil
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        from kova.db import migrate
        migrate(f"{tmp}/t.db")
        conn = connect(f"{tmp}/t.db")
        self.addCleanup(conn.close)
        cfg = {"LOCAL_DOCKER": True, "COOLIFY_READY_TIMEOUT": 180}
        with mock.patch("kova.localdocker.engine_info", return_value={"ok": True, "version": "29.8.0"}), \
             mock.patch("kova.dbservice.server_health", return_value={}):
            out = monitor.check_components(conn, cfg)
        self.assertEqual(out["engine"][0], True)
        self.assertEqual(out["engine"][2], "Docker 29.8.0")

    @unittest.skipUnless(os.name == "nt", "Windows host metrics")
    def test_windows_host_memory_and_cpu_are_measured(self):
        m = sysmetrics.memory()
        self.assertGreater(m["total_bytes"], 0)
        self.assertLessEqual(m["available_bytes"], m["total_bytes"])
        self.assertIsNotNone(sysmetrics.cpu_times())
