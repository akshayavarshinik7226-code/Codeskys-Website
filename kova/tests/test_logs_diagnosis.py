"""Secret redaction in logs, log search/download, rule-based diagnosis and deployment comparison."""
import unittest

from kova import diagnose, logsafety

from .test_platform import PlatformCase


class Redaction(unittest.TestCase):
    def test_patterns(self):
        cases = {
            "token ghp_" + "a" * 36: "ghp_",
            "glpat-" + "b" * 20: "glpat-",
            "auth xoxb-123456789012-abc": "xoxb-",
            "key sk_live_" + "c" * 24: "sk_live_",
            "AKIA" + "D" * 16: "AKIA",
            "jwt eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4": "eyJzdWIi",
            "postgres://admin:hunter22@db:5432/app": "hunter22",
            "PASSWORD=supersecret": "supersecret",
            "api_key: 'abcd1234'": "abcd1234",
            "Authorization: Bearer abcdefghijklmnopqrstuvwxyz": "abcdefghijklmnop",
            "-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----": "MIIE",
            "using kova_" + "e" * 30: "kova_eee",
        }
        for line, leaked in cases.items():
            with self.subTest(line=line[:20]):
                self.assertNotIn(leaked, logsafety.redact(line))

    def test_known_values_and_harmless_lines(self):
        out = logsafety.redact("connecting with s3cr3t-value-123 now", {"DB_PASS": "s3cr3t-value-123", "X": "abc"})
        self.assertEqual(out, "connecting with [secret:DB_PASS] now")
        plain = "added 312 packages in 9s"
        self.assertEqual(logsafety.redact(plain, {"SHORT": "9s"}), plain)      # too short to be redacted


class Diagnosis(unittest.TestCase):
    def rows(self, *lines):
        return [{"id": i + 1, "line": l} for i, l in enumerate(lines)]

    def first(self, *lines, error=""):
        found = diagnose.diagnose(self.rows(*lines), error)
        return found[0] if found else None

    def test_common_failures(self):
        cases = [
            (("npm ERR! code ERESOLVE",), "dependency", "legacy-peer-deps"),
            (("Error: Cannot find module 'express'",), "dependency", "express"),
            (("ModuleNotFoundError: No module named 'pandas'",), "dependency", "requirements.txt"),
            (("npm ERR! Missing script: \"build\"",), "script", "\"build\""),
            (("FATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory",), "memory", "memory"),
            (("Server listening on http://localhost:3000",), "port", "0.0.0.0"),
            (("KeyError: 'DATABASE_URL'",), "env", "DATABASE_URL"),
            (("Error: connect ECONNREFUSED 127.0.0.1:5432",), "database", "DATABASE_URL"),
            (("EACCES: permission denied, open '/app/data.json'",), "permission", "/tmp"),
            (("Error: Could not find a production build in the '.next' directory",), "framework", "next build"),
            (("Failed to find attribute 'app' in 'main'.",), "framework", "gunicorn"),
            (("src/x.ts(3,1): error TS2304: Cannot find name 'foo'.",), "framework", "type errors"),
            (("npm ERR! code E404",), "dependency", "package.json"),
            (("ERR_PNPM_OUTDATED_LOCKFILE  Cannot install with frozen-lockfile",), "lockfile", "lockfile"),
        ]
        for lines, category, hint in cases:
            with self.subTest(line=lines[0][:30]):
                f = self.first(*lines)
                self.assertIsNotNone(f)
                self.assertEqual(f["category"], category)
                self.assertIn(hint, f["suggestion"])
                self.assertEqual(f["line_id"], 1)

    def test_error_text_and_specific_beats_generic(self):
        f = self.first(error="The build finished, but the app did not become available within 120 seconds")
        self.assertEqual(f["category"], "port")
        self.assertIsNone(f["line_id"])
        found = diagnose.diagnose(self.rows("SyntaxError: Unexpected token", "Cannot find module 'react'"))
        self.assertEqual([x["category"] for x in found], ["dependency"])
        self.assertEqual(diagnose.diagnose(self.rows("all good", "built in 2s")), [])


class Endpoints(PlatformCase):
    def test_secret_env_values_never_appear_in_logs(self):
        self.as_student()
        r = self.create(env=[{"key": "STRIPE_KEY", "value": "very-secret-value-42"}])
        dep_id = r.get_json()["deployment_id"]
        self.wait(dep_id)
        from kova.engine import _log
        conn = self.app_conn()
        _log(conn, dep_id, "debug: STRIPE_KEY=very-secret-value-42 loaded")
        # A line written before redaction existed (inserted raw) is still hidden on read.
        conn.execute("INSERT INTO deploy_logs (deployment_id, ts, level, stage, line) VALUES (?,?,?,?,?)",
                     (dep_id, "2026-01-01T00:00:00+00:00", "info", "x", "old very-secret-value-42"))
        conn.commit()
        raw = conn.execute("SELECT line FROM deploy_logs WHERE deployment_id = ? AND line LIKE 'debug%'",
                           (dep_id,)).fetchone()["line"]
        self.assertNotIn("very-secret-value-42", raw)                 # redacted at write time
        for path in (f"/api/deployments/{dep_id}", f"/api/deployments/{dep_id}/logs",
                     f"/api/deployments/{dep_id}/logs?download=1"):
            body = self.client.get(path).get_data(as_text=True)
            self.assertNotIn("very-secret-value-42", body, path)
            self.assertIn("[secret:STRIPE_KEY]", body, path)

    def test_log_search_filter_download(self):
        self.as_student()
        dep_id = self.create().get_json()["deployment_id"]
        self.wait(dep_id)
        r = self.client.get(f"/api/deployments/{dep_id}/logs?q=SIMULATOR")
        self.assertTrue(r.get_json()["count"] >= 1)
        self.assertTrue(all("SIMULATOR" in l["line"].upper() for l in r.get_json()["logs"]))
        warn = self.client.get(f"/api/deployments/{dep_id}/logs?level=warn").get_json()["logs"]
        self.assertTrue(warn and all(l["level"] == "warn" for l in warn))
        dl = self.client.get(f"/api/deployments/{dep_id}/logs?download=1")
        self.assertIn("attachment", dl.headers["Content-Disposition"])
        self.assertEqual(dl.mimetype, "text/plain")

    def test_failed_deployment_is_diagnosed(self):
        self.as_student()
        dep_id = self.create(build_command="npm run build --fail").get_json()["deployment_id"]
        d = self.wait(dep_id)
        self.assertEqual(d["status"], "failed")
        from kova.engine import _log
        _log(self.app_conn(), dep_id, "npm ERR! Missing script: \"build\"", "error")
        body = self.client.get(f"/api/deployments/{dep_id}").get_json()
        self.assertEqual(body["diagnosis"][0]["category"], "script")
        r = self.client.get(f"/api/deployments/{dep_id}/diagnosis").get_json()
        self.assertEqual(r["status"], "failed")

    def test_compare_and_snapshot(self):
        self.as_student()
        first = self.create().get_json()["deployment_id"]
        self.wait(first)
        self.call("patch", "/api/projects/web-app", {"build_command": "vite build --mode prod"})
        self.call("post", "/api/projects/web-app/env", {"key": "NEW_FLAG", "value": "1"})
        second = self.call("post", "/api/projects/web-app/deploy", {}).get_json()
        second_id = (second.get("deployment") or {}).get("id") or second.get("deployment_id")
        self.wait(second_id)
        snap = self.client.get(f"/api/deployments/{first}").get_json()["deployment"]["config"]
        self.assertEqual(snap["framework"], "react")
        self.assertNotIn("value", str(snap))                                    # names only, never values
        r = self.client.get(f"/api/deployments/{first}/compare/{second_id}").get_json()
        self.assertIn({"setting": "build_command", "from": "", "to": "vite build --mode prod"}, r["settings_changed"])
        self.assertEqual(r["env_added"], ["NEW_FLAG"])
        self.assertTrue(r["snapshots_available"])


if __name__ == "__main__":
    unittest.main()
