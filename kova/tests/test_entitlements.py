"""Plan entitlements: build-minute refusal with a visible reason, concurrent-build waiting, alerts, admin overrides."""
from kova import entitlements, jobs
from kova.db import connect, utcnow

from .base import ADMIN
from .test_platform import PlatformCase


class Entitlements(PlatformCase):
    def setUp(self):
        super().setUp()
        self.as_student()
        r = self.create(deploy=False)
        self.assertEqual(r.status_code, 201, r.get_json())
        self.conn = self.app_conn()
        self.pid = self.conn.execute("SELECT id FROM projects WHERE slug = 'web-app'").fetchone()[0]

    def burn_minutes(self, minutes):
        n = self.conn.execute("SELECT COALESCE(MAX(number), 0) FROM deployments WHERE project_id = ?", (self.pid,)).fetchone()[0]
        self.conn.execute("INSERT INTO deployments (project_id, number, status, stage, target, branch, commit_sha, trigger, "
                          "provider, created_at, duration_ms) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                          (self.pid, n + 1, "failed", "failed", "production", "main", "a" * 40, "manual", "simulator",
                           utcnow(), int(minutes * 60000)))
        self.conn.commit()

    def notes(self):
        return [r["title"] for r in self.conn.execute("SELECT title FROM notifications WHERE user_id = ? ORDER BY id",
                                                      (self.student_id,))]

    def test_report_mode_is_the_default_and_never_blocks(self):
        self.burn_minutes(1000)
        self.assertEqual(self.call("post", "/api/projects/web-app/deploy").status_code, 201)
        u = self.client.get("/api/account/usage").get_json()
        self.assertEqual((u["build_minutes_mode"], u["would_block"]), ("report", True))
        self.assertIn("not blocked", u["explanation"])
        self.assertIn("You have used all your build minutes", self.notes())

    def test_grace_existing_accounts_allowance_and_impact_report(self):
        self.app.config.update(BUILD_MINUTES_MODE="enforce", BUILD_MINUTES_GRACE_PCT=10)
        self.burn_minutes(320)                                    # over 300, inside the 10 % grace
        self.assertEqual(self.call("post", "/api/projects/web-app/deploy").status_code, 201)
        self.burn_minutes(20)
        self.app.config.update(BUILD_MINUTES_ENFORCE_FROM="2999-01-01T00:00:00+00:00")   # not started yet
        self.assertEqual(self.call("post", "/api/projects/web-app/deploy").status_code, 201)
        self.app.config.update(BUILD_MINUTES_ENFORCE_FROM="2020-01-01T00:00:00+00:00",
                               BUILD_MINUTES_EXISTING_GRACE_DAYS=100000)           # account predates it: report-only
        self.conn.execute("UPDATE users SET created_at = '2019-06-01T00:00:00+00:00' WHERE id = ?", (self.student_id,))
        self.conn.commit()
        self.assertEqual(self.call("post", "/api/projects/web-app/deploy").status_code, 201)
        self.app.config.update(BUILD_MINUTES_ENFORCE_FROM="", BUILD_MINUTES_ALLOWANCE={"hobby": 5000})
        self.assertEqual(self.call("post", "/api/projects/web-app/deploy").status_code, 201)
        self.assertEqual(self.client.get("/api/account/usage").get_json()["limits"]["build_minutes"], 5000)
        self.app.config.update(BUILD_MINUTES_ALLOWANCE={})
        rep = entitlements.impact_report(self.conn, self.app.config)
        self.assertEqual((rep["over_allowance"], rep["would_be_blocked"]), (1, 1))

    def test_used_build_minutes_refuse_new_deployments_with_the_reason(self):
        self.app.config.update(BUILD_MINUTES_MODE="enforce", BUILD_MINUTES_GRACE_PCT=0)
        self.burn_minutes(300)                                   # the free plan's 300 minutes
        r = self.call("post", "/api/projects/web-app/deploy")
        self.assertEqual(r.status_code, 402)
        self.assertIn("build minutes", r.get_json()["error"])
        self.assertIn("A deployment was not started", self.notes())
        u = self.client.get("/api/account/usage").get_json()
        self.assertEqual((u["build_minutes"], u["limits"]["build_minutes"]), (300.0, 300))

    def test_alerts_at_80_and_100_percent_once(self):
        self.burn_minutes(250)
        owner = self.conn.execute("SELECT * FROM users WHERE id = ?", (self.student_id,)).fetchone()
        self.assertEqual(entitlements.check_alerts(self.conn, owner), [("build_minutes", 80)])
        self.assertEqual(entitlements.check_alerts(self.conn, owner), [])
        self.burn_minutes(60)
        self.assertEqual(entitlements.check_alerts(self.conn, owner), [("build_minutes", 100)])

    def test_bandwidth_is_alerted_not_cut_off(self):
        hour = utcnow()[:13] + ":00"
        self.conn.execute("INSERT INTO site_traffic (project_id, hour, requests, bytes_out) VALUES (?,?,?,?)",
                          (self.pid, hour, 10, 101 * 10 ** 9))            # free plan: 100 GB
        self.conn.commit()
        owner = self.conn.execute("SELECT * FROM users WHERE id = ?", (self.student_id,)).fetchone()
        self.assertEqual(entitlements.check_alerts(self.conn, owner), [("bandwidth", 80), ("bandwidth", 100)])
        self.assertEqual(self.call("post", "/api/projects/web-app/deploy").status_code, 201)   # nothing is blocked

    def test_concurrency_is_report_only_by_default(self):
        self.burn_minutes(1)
        self.conn.execute("UPDATE deployments SET status = 'building', started_at = ? WHERE project_id = ?", (utcnow(), self.pid))
        self.conn.commit()
        dep_id = self.call("post", "/api/projects/web-app/deploy").get_json()["deployment"]["id"]
        self.assertEqual(self.wait(dep_id)["status"], "ready")                  # not made to wait

    def test_concurrent_builds_wait_for_a_slot(self):
        self.app.config.update(CONCURRENCY_MODE="enforce")
        # another build of this owner is running
        self.burn_minutes(1)
        self.conn.execute("UPDATE deployments SET status = 'building', started_at = ? WHERE project_id = ?", (utcnow(), self.pid))
        self.conn.commit()
        r = self.call("post", "/api/projects/web-app/deploy")
        self.assertEqual(r.status_code, 201, r.get_json())
        dep_id = r.get_json()["deployment"]["id"]
        jobs.drain(self.app.config["DATABASE"], self.app.config)
        row = self.conn.execute("SELECT status FROM deployments WHERE id = ?", (dep_id,)).fetchone()
        self.assertEqual(row["status"], "queued")                 # not failed: waiting
        log = [r["line"] for r in self.conn.execute("SELECT line FROM deploy_logs WHERE deployment_id = ?", (dep_id,))]
        self.assertTrue(any("Waiting for a build slot" in x for x in log), log)
        waiting = self.conn.execute("SELECT run_after FROM jobs WHERE kind = 'deploy' AND state = 'pending'").fetchall()
        self.assertEqual(len(waiting), 1)
        # the other build finishes: the waiting one starts on its next turn
        self.conn.execute("UPDATE deployments SET status = 'failed' WHERE id != ? AND project_id = ?", (dep_id, self.pid))
        self.conn.execute("UPDATE jobs SET run_after = ? WHERE state = 'pending'", (utcnow(),))
        self.conn.commit()
        self.assertEqual(self.wait(dep_id)["status"], "ready")

    def test_admin_overrides(self):
        admin = self.app.test_client()
        self.login(ADMIN[0], ADMIN[2], client=admin)
        path = f"/api/admin/users/{self.student_id}/limits"
        self.assertEqual(self.call("put", path, {"limits": {"build_minutes": 9999}}).status_code, 403)
        r = admin.put(path, json={"limits": {"build_minutes": 1000, "concurrent": 2, "team_members": 10}, "note": "hackathon"},
                      headers={"X-CSRF-Token": self.csrf(admin)})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(admin.put(path, json={"limits": {"price": 0}}, headers={"X-CSRF-Token": self.csrf(admin)}).status_code, 422)
        self.burn_minutes(300)
        self.assertEqual(self.call("post", "/api/projects/web-app/deploy").status_code, 201)
        self.assertEqual(self.client.get("/api/overview").get_json()["limits"]["build_minutes"], 1000)
        self.assertEqual(self.client.get("/api/projects/web-app/members").get_json()["member_limit"], 10)
        admin.put(path, json={"limits": {}}, headers={"X-CSRF-Token": self.csrf(admin)})
        self.assertEqual(self.client.get("/api/account/usage").get_json()["overrides"], {})
