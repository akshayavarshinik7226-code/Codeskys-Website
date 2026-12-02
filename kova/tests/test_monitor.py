"""Monitoring: uptime probes and alerts, SSL expiry, components, status page, incidents, metrics ingestion,
traffic counting and authorization. The collector is also run against the local Docker daemon."""
import importlib.util
import shutil
import subprocess
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from kova import monitor
from kova.db import utcnow

from .test_platform import PlatformCase

ROOT = Path(__file__).resolve().parents[1]


def _collector():
    spec = importlib.util.spec_from_file_location("cs_collector", ROOT / "infra" / "metrics" / "collector.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Collector(unittest.TestCase):
    def test_parse_docker_stats_lines(self):
        c = _collector()
        line = ('{"BlockIO":"1.5MB / 0B","CPUPerc":"12.34%","MemUsage":"64MiB / 512MiB","Name":"web-abc123",'
                '"NetIO":"1.2kB / 3.4MB"}')
        s = c.parse(line)[0]
        self.assertEqual((s["name"], s["cpu_pct"], s["mem_bytes"], s["mem_limit"]), ("web-abc123", 12.34, 64 * 1024 ** 2,
                                                                                    512 * 1024 ** 2))
        self.assertEqual((s["net_rx"], s["net_tx"], s["blk_read"], s["blk_write"]), (1200, 3_400_000, 1_500_000, 0))

    def test_parse_inspect_limits_state_and_sizes(self):
        c = _collector()
        info = c.parse_inspect('[{"Name": "/app-x", "RestartCount": 2, "HostConfig": {"NanoCpus": 500000000, '
                               '"Memory": 536870912}, "State": {"Running": true, "StartedAt": "2026-12-02T10:00:00.123456789Z", '
                               '"Health": {"Status": "healthy"}}}, {"Name": "/old", "HostConfig": {"CpuQuota": 50000, '
                               '"CpuPeriod": 100000}, "State": {"Running": false, "Status": "exited", '
                               '"StartedAt": "0001-01-01T00:00:00Z"}}]', now=1796205600 + 90)
        self.assertEqual(info["app-x"], {"cpu_limit": 0.5, "mem_limit_set": 536870912, "restarts": 2, "uptime_s": 90,
                                         "health": "healthy"})
        self.assertEqual((info["old"]["cpu_limit"], info["old"]["uptime_s"], info["old"]["health"]), (0.5, None, "exited"))
        self.assertEqual(c.parse_sizes('{"Names": "app-x", "Size": "8.98MB (virtual 814MB)"}'), {"app-x": 8_980_000})
        self.assertEqual(c.parse('{"Name": "a", "CPUPerc": "1%", "MemUsage": "1MiB / 2MiB", "PIDs": "17"}')[0]["pids"], 17)

    @unittest.skipUnless(shutil.which("docker") and subprocess.run(["docker", "info"], capture_output=True).returncode == 0,
                         "Docker is not running")
    def test_samples_real_containers(self):
        samples = _collector().sample("", with_disk=True)
        self.assertTrue(samples, "no running containers to sample")
        self.assertTrue(all(s["mem_limit"] > 0 for s in samples))
        self.assertTrue(all(s.get("uptime_s") is not None and "restarts" in s and s.get("health") for s in samples))
        self.assertTrue(any(s.get("disk_bytes") is not None for s in samples))


class _Site(BaseHTTPRequestHandler):
    status = 200

    def do_GET(self):
        self.send_response(type(self).status)
        self.end_headers()

    def log_message(self, *a):
        pass


class Monitoring(PlatformCase):
    def setUp(self):
        super().setUp()
        self.app.config.update(MONITOR_ALLOW_PRIVATE=True, METRICS_INGEST_TOKEN="m" * 32)
        self.as_student()
        r = self.create()
        self.assertEqual(r.status_code, 201, r.get_json())
        self.dep = self.wait(r.get_json()["deployment_id"])
        self.conn = self.app_conn()
        self.pid = self.conn.execute("SELECT id FROM projects WHERE slug = 'web-app'").fetchone()[0]

    def notes(self):
        return [r["title"] for r in self.conn.execute("SELECT title FROM notifications WHERE user_id = ? ORDER BY id",
                                                      (self.student_id,))]

    def test_real_http_probe_down_alert_and_recovery(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.conn.execute("UPDATE deployments SET url = ? WHERE id = ?",
                          (f"http://127.0.0.1:{server.server_address[1]}/", self.dep["id"]))
        self.conn.commit()
        t0 = datetime.now(timezone.utc)
        self.assertEqual(monitor.probe_due(self.conn, self.app.config, t0), 1)
        self.assertEqual(monitor.probe_due(self.conn, self.app.config, t0), 0)          # not due again yet
        _Site.status = 503
        self.addCleanup(setattr, _Site, "status", 200)
        monitor.probe_due(self.conn, self.app.config, t0 + timedelta(minutes=6))
        self.assertNotIn("Your app is down", self.notes())                               # one failure is not an outage
        monitor.probe_due(self.conn, self.app.config, t0 + timedelta(minutes=12))
        monitor.probe_due(self.conn, self.app.config, t0 + timedelta(minutes=18))
        self.assertEqual(self.notes().count("Your app is down"), 1)                      # notified once
        _Site.status = 200
        monitor.probe_due(self.conn, self.app.config, t0 + timedelta(minutes=24))
        self.assertIn("Your app is back up", self.notes())
        m = self.client.get("/api/projects/web-app/monitoring?range=24h").get_json()
        self.assertEqual((m["uptime"]["checks"], m["uptime"]["up"]), (5, 2))
        self.assertEqual(m["uptime"]["percent"], 40.0)
        self.assertIsNotNone(m["uptime"]["p50_ms"])
        self.assertEqual([(a["kind"], a["state"]) for a in m["alerts"]], [("down", "closed")])
        self.assertFalse(m["metrics"]["collector"])                     # no collector: no fabricated metrics

    def test_private_targets_are_refused_by_default(self):
        self.app.config.update(MONITOR_ALLOW_PRIVATE=False)
        res = monitor.probe_url(self.app.config, "http://127.0.0.1:9/")
        self.assertFalse(res["ok"])
        self.assertIsNone(res["status"])

    def test_probe_connects_to_the_checked_address_only(self):
        """DNS rebinding: the name resolves once (public), then to 127.0.0.1 — the probe never asks again."""
        from unittest import mock
        self.app.config.update(MONITOR_ALLOW_PRIVATE=False)
        answers = iter([[(2, 1, 6, "", ("93.184.216.34", 443))], [(2, 1, 6, "", ("127.0.0.1", 443))]])
        seen = []

        def pinned(method, url, address, body, headers, timeout=10, ca_certs=None):
            seen.append((method, url, address))
            return type("R", (), {"status_code": 204})()
        with mock.patch("socket.getaddrinfo", side_effect=lambda *a, **k: next(answers)), \
                mock.patch("kova.outhooks.request_pinned", side_effect=pinned):
            res = monitor.probe_url(self.app.config, "https://app.example.test/")
        self.assertEqual(seen, [("GET", "https://app.example.test/", "93.184.216.34")])
        self.assertTrue(res["ok"])

    def test_ssl_expiry_alert(self):
        self.conn.execute("INSERT INTO domains (project_id, hostname, status, verify_token, https, created_at) "
                          "VALUES (?, 'shop.example.test', 'verified', 't', 1, ?)", (self.pid, utcnow()))
        self.conn.commit()
        orig_cert, orig_check = monitor.CERT, None
        monitor.CERT = lambda host, addr, timeout=10: datetime.now(timezone.utc) + timedelta(days=5)
        self.addCleanup(setattr, monitor, "CERT", orig_cert)
        from kova import outhooks
        orig_check = outhooks.checked_target
        outhooks.checked_target = lambda url, allow=False: (url, ["203.0.113.5"])
        self.addCleanup(setattr, outhooks, "checked_target", orig_check)
        self.assertEqual(monitor.check_certificates(self.conn, self.app.config), 1)
        self.assertIn("Certificate expiring soon", self.notes())
        self.assertEqual(monitor.check_certificates(self.conn, self.app.config), 0)     # once a day
        certs = self.client.get("/api/projects/web-app/monitoring").get_json()["certificates"]
        self.assertEqual(certs[0]["hostname"], "shop.example.test")

    def test_metrics_ingestion_maps_containers_and_alerts(self):
        self.conn.execute("UPDATE projects SET provider_ref = 'svc9x8y7' WHERE id = ?", (self.pid,))
        self.conn.commit()
        anon = self.app.test_client()
        sample = {"name": "web-svc9x8y7", "cpu_pct": 20, "mem_bytes": 500 * 2 ** 20, "mem_limit": 512 * 2 ** 20,
                  "net_rx": 10, "net_tx": 20, "blk_read": 0, "blk_write": 0}
        self.assertEqual(anon.post("/api/internal/metrics", json={"samples": [sample]}).status_code, 401)
        self.assertEqual(anon.post("/api/internal/metrics", json={"samples": [sample]},
                                   headers={"Authorization": "Bearer wrong"}).status_code, 401)
        r = anon.post("/api/internal/metrics", json={"samples": [sample, dict(sample, name="someone-else")]},
                      headers={"Authorization": "Bearer " + "m" * 32})
        self.assertEqual(r.get_json(), {"projects": 1})
        self.assertIn("Your app is close to its memory limit", self.notes())
        m = self.client.get("/api/projects/web-app/monitoring").get_json()["metrics"]
        self.assertTrue(m["collector"])
        self.assertEqual(m["series"][0]["mem_bytes"], 500 * 2 ** 20)

    def test_traffic_is_counted_per_hour(self):
        monitor.count_request(self.pid, 200, 1000)
        monitor.count_request(self.pid, 404, 10)
        monitor.count_request(self.pid, 502, 0)
        monitor.flush_traffic(self.app.config["DATABASE"])
        monitor.count_request(self.pid, 200, 5)
        monitor.flush_traffic(self.app.config["DATABASE"])
        t = self.client.get("/api/projects/web-app/monitoring").get_json()["traffic"]
        self.assertEqual((t["requests"], t["errors_4xx"], t["errors_5xx"], t["bytes_out"]), (4, 1, 1, 1015))
        self.assertEqual(t["error_rate"], 0.25)

    def test_components_status_page_and_incidents(self):
        monitor.COMPONENT_CHECK, orig = (lambda conn, cfg: {"web": (True, 3, ""), "queue": (False, None, "lag 900 s")}), \
            monitor.COMPONENT_CHECK
        self.addCleanup(setattr, monitor, "COMPONENT_CHECK", orig)
        t0 = datetime.now(timezone.utc)
        monitor.record_components(self.conn, self.app.config, t0 - timedelta(minutes=5))
        monitor.record_components(self.conn, self.app.config, t0)
        self.assertEqual(monitor.record_components(self.conn, self.app.config, t0), 0)   # interval
        admin_notes = [r[0] for r in self.conn.execute("SELECT title FROM notifications WHERE user_id = ?", (self.admin_id,))]
        self.assertIn("Builds and deployments is failing", admin_notes)
        anon = self.app.test_client()
        s = anon.get("/api/public/status").get_json()
        self.assertEqual(s["status"], "partial_outage")
        self.assertEqual({c["id"]: c["state"] for c in s["components"]}, {"web": "operational", "queue": "outage"})
        self.assertNotIn("lag", str(s))                                  # internal detail stays private
        page = anon.get("/status")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Partial outage", page.data)
        # Incidents: administrators only.
        self.assertEqual(self.call("post", "/api/admin/incidents", {"title": "x", "body": "y"}).status_code, 403)
        self.login("admin@example.test", "correct-horse-battery")
        r = self.call("post", "/api/admin/incidents", {"title": "Builds are slow", "body": "Looking into it.",
                                                         "impact": "major", "components": ["queue"], "notify": True})
        self.assertEqual(r.status_code, 201, r.get_json())
        inc = r.get_json()["incident"]
        self.assertIn("Service incident: Builds are slow", self.notes())
        self.assertEqual(anon.get("/api/public/status").get_json()["status"], "major_outage")
        self.assertEqual(self.call("post", f"/api/admin/incidents/{inc['id']}/updates", {"status": "bogus", "body": "z"})
                         .status_code, 422)
        self.call("post", f"/api/admin/incidents/{inc['id']}/updates", {"status": "resolved", "body": "Fixed."})
        s = anon.get("/api/public/status").get_json()
        self.assertEqual(s["active"], [])
        self.assertEqual(s["recent"][0]["status"], "resolved")
        self.assertIn(b"Fixed.", anon.get("/status").data)
        self.assertEqual(self.client.get("/api/admin/monitoring").status_code, 200)

    def test_status_page_escapes_incident_text(self):
        self.login("admin@example.test", "correct-horse-battery")
        self.call("post", "/api/admin/incidents", {"title": "<script>x()</script>", "body": "<img src=x onerror=y>"})
        page = self.app.test_client().get("/status").data
        self.assertNotIn(b"<script>x()", page)
        self.assertIn(b"&lt;script&gt;", page)

    def test_other_students_cannot_read_monitoring(self):
        from kova.db import connect
        from kova.users import create_user
        conn = connect(self.app.config["DATABASE"])
        create_user(conn, "eve@example.test", "Eve", "eve-password-12345", "student")
        conn.close()
        eve = self.app.test_client()
        self.login("eve@example.test", "eve-password-12345", client=eve)
        self.assertEqual(eve.get("/api/projects/web-app/monitoring").status_code, 404)
        self.assertEqual(eve.get("/api/admin/monitoring").status_code, 403)

    def _ingest(self, ts, **fields):
        sample = {"name": "app-svc9x8y7", "cpu_pct": 10, "mem_bytes": 100 * 2 ** 20, "mem_limit": 512 * 2 ** 20,
                  "net_rx": 0, "net_tx": 0, "blk_read": 0, "blk_write": 0} | fields
        monitor.ingest(self.conn, [sample])
        self.conn.execute("UPDATE app_metrics SET ts = ? WHERE ts = (SELECT MAX(ts) FROM app_metrics) AND rowid = "
                          "(SELECT MAX(rowid) FROM app_metrics)", (ts,))
        self.conn.commit()

    def test_compute_states_live_values_rates_and_peaks(self):
        r = self.client.get("/api/projects/web-app/compute").get_json()
        self.assertEqual(r["state"], "not_deployed")                     # no Coolify app: nothing to measure
        self.conn.execute("UPDATE projects SET provider_ref = 'svc9x8y7' WHERE id = ?", (self.pid,))
        self.conn.commit()
        r = self.client.get("/api/projects/web-app/compute").get_json()
        self.assertEqual((r["state"], r["latest"], r["series"]), ("collector_offline", None, []))
        now = datetime.now(timezone.utc)
        t = [(now - timedelta(seconds=s)).isoformat(timespec="seconds") for s in (180, 120, 60)]
        self._ingest(t[0], cpu_pct=20, net_rx=1000, net_tx=2000, cpu_limit=0.5, pids=4, restarts=0, uptime_s=600,
                     health="running", disk_bytes=4096)
        self._ingest(t[1], cpu_pct=40, mem_bytes=300 * 2 ** 20, net_rx=7000, net_tx=2600, cpu_limit=0.5, pids=6,
                     restarts=0, uptime_s=660, health="running")
        self._ingest(t[2], cpu_pct=10, net_rx=50, net_tx=10, cpu_limit=0.5, pids=5, restarts=1, uptime_s=5,
                     health="starting")                                  # restarted: counters start again
        r = self.client.get("/api/projects/web-app/compute?range=1h").get_json()
        self.assertEqual(r["state"], "live")
        l = r["latest"]
        self.assertEqual((l["cpu_pct"], l["cpu_of_limit_pct"], l["restarts"], l["uptime_s"], l["health"]), (10, 20.0, 1, 5, "starting"))
        self.assertEqual(l["disk_bytes"], 4096)                          # last measured disk value is carried
        self.assertIsNone(l["net_rx_rate"])                              # never a negative rate after a restart
        self.assertEqual(r["peaks"]["cpu_of_limit_pct"], 80.0)
        self.assertEqual(r["peaks"]["mem_bytes"], 300 * 2 ** 20)
        self.assertEqual(r["peaks"]["net_rx_rate"], 100.0)               # (7000 - 1000) bytes / 60 s
        self.assertEqual(r["enforced"], {"cpus": 0.5, "memory_bytes": 512 * 2 ** 20})
        self.assertEqual(len(r["series"]), 3)

    def test_compute_keeps_unknown_fields_empty_and_worst_health(self):
        self.conn.execute("UPDATE projects SET provider_ref = 'svc9x8y7' WHERE id = ?", (self.pid,))
        self.conn.commit()
        monitor.ingest(self.conn, [{"name": "web-svc9x8y7", "cpu_pct": 1, "mem_bytes": 1, "mem_limit": 2, "health": "healthy",
                                    "uptime_s": 100},
                                   {"name": "worker-svc9x8y7", "cpu_pct": 2, "mem_bytes": 1, "mem_limit": 2, "health": "unhealthy",
                                    "uptime_s": 50, "pids": "x"}])
        row = self.conn.execute("SELECT containers, health, uptime_s, pids, disk_bytes, cpu_limit FROM app_metrics").fetchone()
        self.assertEqual(tuple(row), (2, "unhealthy", 50, None, None, None))

    def test_platform_capabilities_follow_real_configuration(self):
        caps = self.client.get("/api/platform/status").get_json()["capabilities"]
        self.assertEqual(caps, {"deployments": False, "databases": [], "storage": False, "volumes": False,
                                "functions": False, "pipelines": False, "ai": False, "metrics": False})
        self.app.config.update(PIPELINES_RUNNER_URL="http://runner:9", PIPELINES_RUNNER_TOKEN="x" * 32, VOLUMES_ENABLED=True)
        self.conn.execute("UPDATE projects SET provider_ref = 'svc9x8y7' WHERE id = ?", (self.pid,))
        self.conn.commit()
        monitor.ingest(self.conn, [{"name": "app-svc9x8y7", "cpu_pct": 1, "mem_bytes": 1, "mem_limit": 2}])
        caps = self.client.get("/api/platform/status").get_json()["capabilities"]
        self.assertTrue(caps["pipelines"] and caps["volumes"] and caps["metrics"])

    def test_other_students_cannot_read_compute(self):
        from kova.db import connect
        from kova.users import create_user
        conn = connect(self.app.config["DATABASE"])
        create_user(conn, "eve@example.test", "Eve", "eve-password-12345", "student")
        conn.close()
        eve = self.app.test_client()
        self.login("eve@example.test", "eve-password-12345", client=eve)
        self.assertEqual(eve.get("/api/projects/web-app/compute").status_code, 404)
        self.assertEqual(self.app.test_client().get("/api/projects/web-app/compute").status_code, 401)

    def test_retention_prunes_old_rows(self):
        self.conn.execute("INSERT INTO uptime_checks (project_id, ts, ok) VALUES (?, '2020-01-01T00:00:00+00:00', 1)",
                          (self.pid,))
        self.conn.commit()
        monitor.sweep(self.conn, dict(self.app.config, MONITOR_INTERVAL=0, STATUS_INTERVAL=0))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM uptime_checks").fetchone()[0], 0)
