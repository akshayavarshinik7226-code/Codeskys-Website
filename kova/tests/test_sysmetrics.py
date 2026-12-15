"""Admin system metrics, capacity estimates and sampled history."""
import os
import sys

from kova import jobs, sysmetrics

from .base import ADMIN
from .test_platform import PlatformCase


class SystemMetrics(PlatformCase):
    def test_admin_only(self):
        self.assertEqual(self.client.get("/api/admin/system").status_code, 401)
        self.as_student()
        self.assertEqual(self.client.get("/api/admin/system").status_code, 403)

    def test_real_host_numbers_and_capacity(self):
        self.login(ADMIN[0], ADMIN[2])
        body = self.client.get("/api/admin/system").get_json()
        mem = body["host"]["memory"]
        if sys.platform.startswith("linux") or os.name == "nt":   # /proc (the VPS) or GlobalMemoryStatusEx (local)
            self.assertGreater(mem["total_bytes"], 0)
            self.assertLessEqual(mem["used_bytes"], mem["total_bytes"])
        else:                                               # no source: shown as unavailable, never invented
            self.assertIsNone(mem)
        self.assertGreater(body["host"]["disk"]["total_bytes"], 0)
        self.assertGreaterEqual(body["host"]["cpu_cores"], 1)
        cap = body["capacity"]
        self.assertGreaterEqual(cap["active_apps_typical"], cap["active_apps_guaranteed"])
        self.assertTrue(cap["assumptions"])
        self.assertIn("static_artifacts_bytes", body["platform"]["storage"])
        self.assertNotIn(self.app.config["INSTANCE_DIR"], str(body))       # no server paths leak

    def test_sampling_is_rate_limited_and_history_served(self):
        conn = self.app_conn()
        self.assertTrue(sysmetrics.maybe_sample(conn, self.app.config))
        self.assertFalse(sysmetrics.maybe_sample(conn, self.app.config))   # within SAMPLE_EVERY
        jobs.sweep(conn, self.app.config)                                   # the worker path also works
        self.login(ADMIN[0], ADMIN[2])
        samples = self.client.get("/api/admin/system/history?hours=1").get_json()["samples"]
        self.assertEqual(len(samples), 1)
        if sys.platform.startswith("linux") or os.name == "nt":
            self.assertGreater(samples[0]["mem_total_bytes"], 0)
        else:
            self.assertIsNone(samples[0]["mem_total_bytes"])
