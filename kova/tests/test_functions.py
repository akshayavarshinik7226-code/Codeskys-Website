"""Serverless functions: cron, API, triggers, retries and dead letters, quotas, isolation; real runner on Docker.

The real-runner tests start ``infra/functions/runner.py`` in this process and run real containers.
They run when Docker and the two runtime images are present (skipped otherwise):
  docker pull python:3.12-alpine && docker pull node:20-alpine
"""
import hashlib
import hmac
import importlib.util
import json
import os
import shutil
import subprocess
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

from kova import functions

from .test_platform import PlatformCase

PY_OK = "def handler(event, context):\n    print('hello from the function')\n    return {'echo': event}\n"
RUNNER_TOKEN = "t" * 40


class Cron(unittest.TestCase):
    def at(self, *a):
        return datetime(*a, tzinfo=timezone.utc)

    def test_fields(self):
        self.assertTrue(functions.cron_matches("*/15 * * * *", self.at(2026, 11, 29, 10, 30)))
        self.assertFalse(functions.cron_matches("*/15 * * * *", self.at(2026, 11, 29, 10, 31)))
        self.assertTrue(functions.cron_matches("0 9 * * 1-5", self.at(2026, 11, 30, 9, 0)))     # Monday
        self.assertFalse(functions.cron_matches("0 9 * * 1-5", self.at(2026, 11, 29, 9, 0)))    # Sunday
        self.assertTrue(functions.cron_matches("0 0 * * 7", self.at(2026, 11, 29, 0, 0)))       # 7 = Sunday
        self.assertTrue(functions.cron_matches("30 2 1,15 * *", self.at(2026, 12, 15, 2, 30)))
        # Both day fields set: either may match (classic cron).
        self.assertTrue(functions.cron_matches("0 0 1 * 1", self.at(2026, 11, 30, 0, 0)))

    def test_refusals(self):
        for bad in ("", "* * * *", "61 * * * *", "* * * * * *", "a * * * *", "*/0 * * * *", "* * * * *", "*/2 * * * *"):
            with self.subTest(bad=bad), self.assertRaises(functions.FunctionError):
                functions.parse_cron(bad)
        functions.parse_cron("*/5 * * * *")


class FakeRunner:
    def __init__(self):
        self.calls, self.answers = [], []

    def __call__(self, cfg, body):
        self.calls.append(body)
        if self.answers:
            a = self.answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        return {"status": "ok", "result": {"echo": body["event"]}, "logs": "ran " + json.dumps(body["env"]),
                "duration_ms": 12}


class FunctionsApi(PlatformCase):
    def setUp(self):
        super().setUp()
        self.app.config.update(FUNCTIONS_RUNNER_URL="http://runner.test", FUNCTIONS_RUNNER_TOKEN=RUNNER_TOKEN)
        self.runner = FakeRunner()
        orig = functions.RUNNER
        functions.RUNNER = self.runner
        self.addCleanup(setattr, functions, "RUNNER", orig)
        self.as_student()
        self.create(deploy=False)

    def make(self, **extra):
        body = {"name": "hello", "runtime": "python3.12", "code": PY_OK} | extra
        r = self.call("post", "/api/projects/web-app/functions", body)
        self.assertEqual(r.status_code, 201, r.get_json())
        return r.get_json()["function"]

    def base(self, f):
        return f"/api/projects/web-app/functions/{f['id']}"

    def test_unavailable_without_a_runner(self):
        self.app.config.update(FUNCTIONS_RUNNER_URL="")
        data = self.client.get("/api/projects/web-app/functions").get_json()
        self.assertFalse(data["available"])
        self.assertEqual(self.call("post", "/api/projects/web-app/functions",
                                   {"name": "x1", "runtime": "node20", "code": "x"}).status_code, 422)

    def test_validation_and_plan_limits(self):
        for bad in ({"name": "Bad Name"}, {"runtime": "ruby"}, {"code": ""}, {"timeout_s": 999},
                    {"memory_mb": 4096}, {"schedule": "* * * * *"}, {"events": ["nope"]}, {"retries": 9}):
            with self.subTest(bad=bad):
                body = {"name": "ok-name", "runtime": "python3.12", "code": PY_OK} | bad
                self.assertEqual(self.call("post", "/api/projects/web-app/functions", body).status_code, 422)
        self.make(name="one")
        self.make(name="two")
        r = self.call("post", "/api/projects/web-app/functions", {"name": "three", "runtime": "node20", "code": "x"})
        self.assertIn("allows 2 function", r.get_json()["error"])          # hobby
        self.assertEqual(self.call("post", "/api/projects/web-app/functions",
                                   {"name": "one", "runtime": "node20", "code": "x"}).status_code, 422)

    def test_invoke_versions_rollback_and_secrets(self):
        f = self.make()
        self.assertEqual(f["version"], 1)
        self.assertEqual(self.call("put", self.base(f) + "/secrets", {"key": "API_KEY", "value": "sup3r-s3cret"}).status_code, 200)
        self.assertEqual(self.call("put", self.base(f) + "/secrets", {"key": "bad key", "value": "x"}).status_code, 422)
        inv = self.call("post", self.base(f) + "/invoke", {"event": {"n": 1}}).get_json()["invocation"]
        self.assertEqual(inv["status"], "ok")
        self.assertEqual(inv["result"], {"echo": {"n": 1}})
        self.assertEqual(self.runner.calls[-1]["env"], {"API_KEY": "sup3r-s3cret"})
        self.assertNotIn("sup3r-s3cret", inv["logs"])                   # secrets never reach the log
        detail = self.client.get(self.base(f)).get_json()
        self.assertEqual(detail["secrets"], ["API_KEY"])
        self.assertNotIn("sup3r-s3cret", json.dumps(detail))
        from kova.db import connect
        conn = connect(self.app.config["DATABASE"])
        cipher = conn.execute("SELECT value_cipher FROM function_secrets").fetchone()[0]
        conn.close()
        self.assertNotIn("sup3r-s3cret", cipher)

        self.assertEqual(self.call("post", self.base(f) + "/versions", {"code": "def handler(e, c):\n    return 2\n"})
                         .get_json()["version"], 2)
        self.call("post", self.base(f) + "/invoke")
        self.assertIn("return 2", self.runner.calls[-1]["code"])
        self.assertEqual(self.call("post", self.base(f) + "/rollback", {"version": 1}).get_json()["function"]["version"], 1)
        self.call("post", self.base(f) + "/invoke")
        self.assertEqual(self.runner.calls[-1]["code"], PY_OK)
        self.assertEqual(self.call("post", self.base(f) + "/rollback", {"version": 7}).status_code, 422)
        versions = self.client.get(self.base(f)).get_json()["versions"]
        self.assertEqual([(v["number"], v["active"]) for v in versions], [(2, False), (1, True)])

    def test_background_retries_then_dead_letter_and_replay(self):
        f = self.make(retries=2)
        fail = {"status": "error", "error": "boom", "logs": "", "duration_ms": 3}
        self.runner.answers = [fail, fail, fail]
        r = self.call("post", self.base(f) + "/invoke", {"event": {"job": 1}, "background": True})
        self.assertEqual(r.status_code, 202)
        inv_id = r.get_json()["invocation_id"]
        from kova.db import connect
        conn = connect(self.app.config["DATABASE"])
        self.addCleanup(conn.close)
        for _ in range(3):                                   # backoff: make each retry due now
            conn.execute("UPDATE jobs SET run_after = '2000-01-01T00:00:00+00:00' WHERE state = 'pending'")
            conn.commit()
            self.work()
        inv = self.client.get(self.base(f) + f"/invocations/{inv_id}").get_json()["invocation"]
        self.assertEqual((inv["status"], inv["attempt"], inv["max_attempts"]), ("dead", 3, 3))
        self.assertEqual(len(self.runner.calls), 3)
        dead = self.client.get(self.base(f) + "/invocations?status=dead").get_json()["invocations"]
        self.assertEqual([d["id"] for d in dead], [inv_id])
        self.assertEqual(self.client.get(self.base(f)).get_json()["function"]["dead_letters"], 1)
        r = self.call("post", self.base(f) + f"/invocations/{inv_id}/replay")
        self.assertEqual(r.status_code, 202)
        self.work()
        again = self.client.get(self.base(f) + f"/invocations/{r.get_json()['invocation_id']}").get_json()["invocation"]
        self.assertEqual((again["status"], again["trigger"], again["event"]), ("ok", "replay", {"job": 1}))

    def test_retry_succeeds_on_second_attempt(self):
        f = self.make(retries=1)
        self.runner.answers = [{"status": "timeout", "error": "exceeded 10 s", "logs": "", "duration_ms": 10000}]
        inv_id = self.call("post", self.base(f) + "/invoke", {"background": True}).get_json()["invocation_id"]
        conn = self.app_conn()
        self.work()
        conn.execute("UPDATE jobs SET run_after = '2000-01-01T00:00:00+00:00' WHERE state = 'pending'")
        conn.commit()
        self.work()
        inv = self.client.get(self.base(f) + f"/invocations/{inv_id}").get_json()["invocation"]
        self.assertEqual((inv["status"], inv["attempt"]), ("ok", 2))

    def test_delayed_job_waits(self):
        f = self.make()
        self.call("post", self.base(f) + "/invoke", {"delay": 3600})
        self.work()
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.client.get(self.base(f)).get_json()["function"]["queued"], 1)

    def test_concurrency_limit_requeues_background_and_refuses_sync(self):
        f = self.make(concurrency=1)
        conn = self.app_conn()
        from kova.db import utcnow
        conn.execute("INSERT INTO function_invocations (function_id, project_id, owner_id, trigger, status, created_at, "
                     "started_at) VALUES (?, 1, ?, 'http', 'running', ?, ?)", (f["id"], self.student_id, utcnow(), utcnow()))
        conn.commit()
        self.assertEqual(self.call("post", self.base(f) + "/invoke").status_code, 429)
        self.call("post", self.base(f) + "/invoke", {"background": True})
        self.work()
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(conn.execute("SELECT requeues FROM function_invocations WHERE status = 'queued'").fetchone()[0], 1)

    def test_monthly_quota_is_enforced_with_a_clear_message(self):
        f = self.make()
        conn = self.app_conn()
        from kova.db import utcnow
        conn.executemany("INSERT INTO function_invocations (function_id, project_id, owner_id, trigger, status, created_at) "
                         "VALUES (?, 1, ?, 'manual', 'ok', ?)", [(f["id"], self.student_id, utcnow())] * 5000)
        conn.commit()
        r = self.call("post", self.base(f) + "/invoke")
        self.assertEqual(r.status_code, 429)
        self.assertIn("5,000 function invocations are used up", r.get_json()["error"])
        self.assertEqual(self.call("post", self.base(f) + "/invoke", {"background": True}).status_code, 429)
        self.assertEqual(self.client.get("/api/projects/web-app/functions").get_json()["used_this_month"], 5000)

    def test_http_trigger_is_sandboxed(self):
        f = self.make(http_enabled=True)
        self.assertEqual(f["url"], "/fn/web-app/hello")
        self.runner.answers = [{"status": "ok", "duration_ms": 5, "logs": "", "result": {
            "statusCode": 201, "body": "<script>alert(1)</script>",
            "headers": {"Content-Type": "text/html", "Set-Cookie": "session=evil", "Location": "https://evil.test",
                        "Content-Security-Policy": "default-src *", "X-Fn-Trace": "abc"}}}]
        anon = self.app.test_client()
        anon.set_cookie("session", "the-dashboard-session")
        r = anon.post("/fn/web-app/hello/sub/path?q=1", data="hi", headers={"Authorization": "Bearer x", "X-Thing": "1"})
        self.assertEqual(r.status_code, 201)
        self.assertTrue(r.headers["Content-Security-Policy"].startswith("sandbox"))
        self.assertNotIn("Set-Cookie", r.headers)
        self.assertNotIn("Location", r.headers)
        self.assertEqual(r.headers["X-Fn-Trace"], "abc")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        event = self.runner.calls[-1]["event"]
        self.assertEqual((event["method"], event["path"], event["query"], event["body"]), ("POST", "/sub/path", {"q": "1"}, "hi"))
        self.assertNotIn("cookie", event["headers"])
        self.assertNotIn("authorization", event["headers"])
        self.assertEqual(event["headers"]["x-thing"], "1")
        # Redirect status codes are not passed on either.
        self.runner.answers = [{"status": "ok", "result": {"statusCode": 302, "body": ""}, "logs": "", "duration_ms": 1}]
        self.assertEqual(anon.get("/fn/web-app/hello").status_code, 200)
        self.runner.answers = [{"status": "timeout", "error": "x", "logs": "", "duration_ms": 1}]
        self.assertEqual(anon.get("/fn/web-app/hello").status_code, 504)
        self.call("patch", self.base(f), {"http_enabled": False})
        self.assertEqual(anon.get("/fn/web-app/hello").status_code, 404)
        self.assertEqual(anon.get("/fn/web-app/nothing").status_code, 404)

    def test_signed_webhook_trigger(self):
        f = self.make()
        made = self.call("post", self.base(f) + "/webhook").get_json()
        anon = self.app.test_client()
        body = b'{"order": 7}'
        good = "sha256=" + hmac.new(made["secret"].encode(), body, hashlib.sha256).hexdigest()
        self.assertEqual(anon.post(made["webhook_url"], data=body, headers={"X-Codeskys-Signature": "sha256=00"}).status_code, 401)
        self.assertEqual(anon.post(made["webhook_url"], data=body).status_code, 401)
        r = anon.post(made["webhook_url"], data=body, headers={"X-Codeskys-Signature": good})
        self.assertEqual(r.status_code, 202)
        self.work()
        self.assertEqual(self.runner.calls[-1]["event"]["body"], {"order": 7})
        # A new secret replaces the URL and the old one stops working.
        again = self.call("post", self.base(f) + "/webhook").get_json()
        self.assertNotEqual(again["webhook_url"], made["webhook_url"])
        self.assertEqual(anon.post(made["webhook_url"], data=body, headers={"X-Codeskys-Signature": good}).status_code, 404)

    def test_schedule_runs_once_per_matching_minute(self):
        f = self.make(schedule="*/5 * * * *")
        conn = self.app_conn()
        at = datetime(2026, 11, 29, 10, 5, 12, tzinfo=timezone.utc)
        self.assertEqual(functions.sweep(conn, self.app.config, at), 1)
        self.assertEqual(functions.sweep(conn, self.app.config, at.replace(second=40)), 0)      # same minute
        self.assertEqual(functions.sweep(conn, self.app.config, at.replace(minute=6)), 0)       # no match
        self.assertEqual(functions.sweep(conn, self.app.config, at.replace(minute=10)), 1)
        self.call("patch", self.base(f), {"status": "paused"})
        self.assertEqual(functions.sweep(conn, self.app.config, at.replace(minute=15)), 0)

    def test_events_trigger_subscribed_functions(self):
        self.make(name="on-ready", events=["deploy.ready"])
        from kova.outhooks import emit
        conn = self.app_conn()
        emit(conn, 1, "deploy.failed", {"x": 1})
        emit(conn, 1, "deploy.ready", {"x": 2})
        self.work()
        self.assertEqual([c["event"] for c in self.runner.calls], [{"event": "deploy.ready", "data": {"x": 2}}])

    def test_runner_outage_is_retried_not_lost(self):
        f = self.make(retries=1)
        self.runner.answers = [functions.RunnerUnavailable("down")]
        inv_id = self.call("post", self.base(f) + "/invoke", {"background": True}).get_json()["invocation_id"]
        self.work()
        inv = self.client.get(self.base(f) + f"/invocations/{inv_id}").get_json()["invocation"]
        self.assertEqual(inv["status"], "retrying")
        self.assertIn("runner is unavailable", inv["error"])

    def test_other_students_cannot_see_or_run_functions(self):
        f = self.make(http_enabled=True)
        self.call("put", self.base(f) + "/secrets", {"key": "K", "value": "v"})
        from kova.db import connect
        from kova.users import create_user
        conn = connect(self.app.config["DATABASE"])
        create_user(conn, "eve@example.test", "Eve", "eve-password-12345", "student")
        conn.close()
        eve = self.app.test_client()
        self.login("eve@example.test", "eve-password-12345", client=eve)
        tok = {"X-CSRF-Token": self.csrf(eve)}
        base = self.base(f)
        self.assertEqual(eve.get("/api/projects/web-app/functions").status_code, 404)
        self.assertEqual(eve.post("/api/projects/web-app/functions", json={"name": "x1", "runtime": "node20", "code": "x"},
                                  headers=tok).status_code, 404)
        for method, path, body in (("get", base, None), ("patch", base, {"status": "paused"}),
                                   ("post", base + "/invoke", {}), ("post", base + "/versions", {"code": "x"}),
                                   ("post", base + "/rollback", {"version": 1}), ("put", base + "/secrets", {"key": "K", "value": "x"}),
                                   ("delete", base + "/secrets/K", None), ("post", base + "/webhook", None),
                                   ("get", base + "/invocations", None), ("delete", base, {"confirm": "hello"})):
            with self.subTest(method=method, path=path):
                self.assertEqual(getattr(eve, method)(path, json=body, headers=tok).status_code, 404)
        self.assertEqual(self.client.get(base).status_code, 200)

    def test_delete_requires_name_and_cascades_with_the_project(self):
        f = self.make()
        self.call("post", self.base(f) + "/invoke")
        self.assertEqual(self.call("delete", self.base(f), {"confirm": "nope"}).status_code, 400)
        self.assertEqual(self.call("delete", self.base(f), {"confirm": "hello"}).status_code, 200)
        conn = self.app_conn()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM function_invocations").fetchone()[0], 0)
        self.make(name="again")
        self.call("delete", "/api/projects/web-app", {"confirm": "web-app"})
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM functions").fetchone()[0], 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM function_versions").fetchone()[0], 0)

    def test_old_records_are_pruned(self):
        f = self.make()
        conn = self.app_conn()
        conn.execute("INSERT INTO function_invocations (function_id, project_id, owner_id, trigger, status, created_at) "
                     "VALUES (?, 1, ?, 'manual', 'ok', '2020-01-01T00:00:00+00:00')", (f["id"], self.student_id))
        conn.execute("INSERT INTO function_invocations (function_id, project_id, owner_id, trigger, status, created_at) "
                     "VALUES (?, 1, ?, 'manual', 'queued', '2020-01-01T00:00:00+00:00')", (f["id"], self.student_id))
        conn.commit()
        functions.sweep(conn, self.app.config)
        self.assertEqual([r[0] for r in conn.execute("SELECT status FROM function_invocations")], ["queued"])


# ---------------------------------------------------------------- real containers

def _docker_ready():
    if not shutil.which("docker"):
        return False
    try:
        for image in ("python:3.12-alpine", "node:20-alpine"):
            if subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=30).returncode:
                return False
        return True
    except Exception:  # noqa: BLE001
        return False


def _load_runner():
    path = Path(__file__).resolve().parents[1] / "infra" / "functions" / "runner.py"
    spec = importlib.util.spec_from_file_location("codeskys_fn_runner", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@unittest.skipUnless(_docker_ready(), "Docker or the function runtime images are not available")
class RealRunner(PlatformCase):
    @classmethod
    def setUpClass(cls):
        from http.server import ThreadingHTTPServer
        cls.mod = _load_runner()
        cls.mod.Handler.token = RUNNER_TOKEN
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), cls.mod.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        super().setUp()
        self.app.config.update(FUNCTIONS_RUNNER_URL=self.url, FUNCTIONS_RUNNER_TOKEN=RUNNER_TOKEN)
        self.upgrade_student("pro")
        self.as_student()
        self.create(deploy=False)

    def run_code(self, code, runtime="python3.12", **settings):
        name = "f" + os.urandom(3).hex()
        r = self.call("post", "/api/projects/web-app/functions",
                      {"name": name, "runtime": runtime, "code": code} | settings)
        self.assertEqual(r.status_code, 201, r.get_json())
        f = r.get_json()["function"]
        return f, self.call("post", f"/api/projects/web-app/functions/{f['id']}/invoke", {"event": {"n": 41}}) \
            .get_json()["invocation"]

    def test_runner_refuses_without_token_and_reports_health(self):
        import requests
        self.assertEqual(requests.post(self.url + "/run", json={}, timeout=5).status_code, 401)
        self.assertEqual(requests.post(self.url + "/run", json={}, timeout=5,
                                       headers={"Authorization": "Bearer wrong"}).status_code, 401)
        h = requests.get(self.url + "/health", timeout=5).json()
        self.assertEqual(h["runtimes"], ["node20", "python3.12"])

    def test_python_and_node_run_and_return(self):
        f, inv = self.run_code("import os\ndef handler(event, context):\n    print('log line')\n"
                               "    return {'n': event['n'] + 1, 'key': os.environ.get('API_KEY')}\n")
        self.assertEqual(inv["status"], "ok", inv)
        self.assertEqual(inv["result"], {"n": 42, "key": None})
        self.assertIn("log line", inv["logs"])
        _, inv = self.run_code("module.exports.handler = async (event) => ({ n: event.n + 1, v: process.version });",
                               runtime="node20")
        self.assertEqual(inv["status"], "ok", inv)
        self.assertEqual(inv["result"]["n"], 42)
        self.assertTrue(inv["result"]["v"].startswith("v20"))

    def test_secrets_reach_the_function_but_not_the_log(self):
        name = "sec" + os.urandom(2).hex()
        f = self.call("post", "/api/projects/web-app/functions", {
            "name": name, "runtime": "python3.12",
            "code": "def handler(e, c):\n    print('key is', c['env']['API_KEY'])\n    return len(c['env']['API_KEY'])\n"}
        ).get_json()["function"]
        base = f"/api/projects/web-app/functions/{f['id']}"
        self.call("put", base + "/secrets", {"key": "API_KEY", "value": "real-secret-value"})
        inv = self.call("post", base + "/invoke").get_json()["invocation"]
        self.assertEqual((inv["status"], inv["result"]), ("ok", 17))
        self.assertIn("key is ********", inv["logs"])
        self.assertNotIn("real-secret-value", inv["logs"])

    def test_isolation_inside_the_container(self):
        code = (
            "import os, socket\n"
            "def handler(event, context):\n"
            "    out = {'uid': os.getuid()}\n"
            "    try:\n"
            "        socket.create_connection(('1.1.1.1', 53), timeout=3); out['net'] = 'open'\n"
            "    except OSError as e:\n"
            "        out['net'] = 'blocked'\n"
            "    try:\n"
            "        open('/etc/codeskys-test', 'w'); out['rootfs'] = 'writable'\n"
            "    except OSError:\n"
            "        out['rootfs'] = 'read-only'\n"
            "    try:\n"
            "        open('/tmp/x.sh', 'w').write('#!/bin/sh\\necho hi'); os.chmod('/tmp/x.sh', 0o755)\n"
            "        os.system('/tmp/x.sh > /tmp/out 2>&1'); out['tmp_exec'] = open('/tmp/out').read().strip()\n"
            "    except OSError as e:\n"
            "        out['tmp_exec'] = 'refused'\n"
            "    out['docker_sock'] = os.path.exists('/var/run/docker.sock')\n"
            "    out['env'] = sorted(k for k in os.environ if k not in ('PATH', 'HOME', 'HOSTNAME', 'LANG', 'GPG_KEY', 'PYTHON_VERSION', 'PYTHON_SHA256'))\n"
            "    return out\n")
        _, inv = self.run_code(code)
        self.assertEqual(inv["status"], "ok", inv)
        r = inv["result"]
        self.assertEqual(r["uid"], 65534)
        self.assertEqual(r["net"], "blocked")
        self.assertEqual(r["rootfs"], "read-only")
        self.assertNotEqual(r["tmp_exec"], "hi")                   # /tmp is noexec
        self.assertFalse(r["docker_sock"])
        self.assertEqual(r["env"], [])                             # no platform variables leak in

    def test_timeout_and_memory_limits(self):
        _, inv = self.run_code("import time\ndef handler(e, c):\n    time.sleep(30)\n", timeout_s=2)
        self.assertEqual(inv["status"], "timeout", inv)
        self.assertLess(inv["duration_ms"], 15000)
        _, inv = self.run_code("def handler(e, c):\n    b = []\n    while True:\n        b.append(bytearray(8 * 1024 * 1024))\n",
                               memory_mb=64)
        self.assertEqual(inv["status"], "oom", inv)
        _, inv = self.run_code("def handler(e, c):\n    raise ValueError('bad input')\n")
        self.assertEqual(inv["status"], "error")
        self.assertIn("ValueError: bad input", inv["error"])

    def test_http_trigger_end_to_end(self):
        name = "web" + os.urandom(2).hex()
        self.call("post", "/api/projects/web-app/functions", {
            "name": name, "runtime": "node20", "http_enabled": True,
            "code": "exports.handler = async (e) => ({ statusCode: 200, headers: {'Content-Type': 'application/json'}, "
                    "body: JSON.stringify({ hi: e.query.name, method: e.method }) });"})
        r = self.app.test_client().get(f"/fn/web-app/{name}?name=ada")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertEqual(r.get_json(), {"hi": "ada", "method": "GET"})

    def test_no_containers_are_left_behind(self):
        self.run_code("def handler(e, c):\n    return 1\n")
        left = subprocess.run(["docker", "ps", "-aq", "--filter", "label=codeskys.function=1"],
                              capture_output=True, text=True, timeout=30).stdout.split()
        self.assertEqual(left, [])
