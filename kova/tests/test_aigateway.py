"""AI gateway against two real local OpenAI-compatible HTTP servers (one failing): off by default, admin-only
providers with encrypted keys, project keys, fallback, metering, streaming, limits, budget, assistance."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kova.db import connect

from .base import ADMIN
from .test_platform import PlatformCase

SEEN = []


class _Good(BaseHTTPRequestHandler):
    def _json(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._json(200, {"data": [{"id": "tiny-model"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append({"auth": self.headers.get("Authorization"), "body": body})
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for word in ("Hello", " there"):
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": word}}]}).encode() + b"\n\n")
            self.wfile.write(b"data: " + json.dumps({"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2}}).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self._json(200, {"id": "x", "model": body["model"], "choices": [{"message": {"role": "assistant", "content": "Fix: set PORT."}}],
                         "usage": {"prompt_tokens": 100, "completion_tokens": 20}})

    def log_message(self, *a):
        pass


class _Broken(_Good):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self._json(500, {"error": "down"})


def _serve(handler):
    s = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


class AIGateway(PlatformCase):
    @classmethod
    def setUpClass(cls):
        cls.good, cls.bad = _serve(_Good), _serve(_Broken)

    @classmethod
    def tearDownClass(cls):
        cls.good.shutdown()
        cls.bad.shutdown()

    def setUp(self):
        super().setUp()
        SEEN.clear()
        self.admin = self.app.test_client()
        self.login(ADMIN[0], ADMIN[2], client=self.admin)
        self.as_student()
        self.create(deploy=False)

    def adm(self, method, path, body=None):
        return getattr(self.admin, method)(path, json=body or {}, headers={"X-CSRF-Token": self.csrf(self.admin)})

    def setup_gateway(self):
        self.app.config.update(AI_GATEWAY=True)
        for name, srv, prio, key in (("broken", self.bad, 1, ""), ("local", self.good, 2, "sk-local-123")):
            r = self.adm("post", "/api/admin/ai/providers", {"name": name, "base_url": f"http://127.0.0.1:{srv.server_address[1]}/v1",
                                                             "models": "tiny-model", "priority": prio, "api_key": key,
                                                             "price_in_per_1k": 0.5, "price_out_per_1k": 1.5})
            self.assertEqual(r.status_code, 201, r.get_json())
        key = self.call("post", "/api/projects/web-app/ai/keys", {"name": "app"}).get_json()["key"]
        return {"Authorization": "Bearer " + key}

    def test_off_by_default_and_admin_only(self):
        self.assertFalse(self.client.get("/api/projects/web-app/ai").get_json()["enabled"])
        self.assertEqual(self.call("post", "/api/admin/ai/providers", {"base_url": "http://x/v1", "models": "m"}).status_code, 403)
        r = self.call("post", "/api/projects/web-app/ai/assist", {"task": "explain_failure"}).get_json()
        self.assertIsNone(r["ai"])
        self.assertIn("rule-based", r["note"])
        key = self.call("post", "/api/projects/web-app/ai/keys", {}).get_json()["key"]
        r = self.client.post("/api/ai/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]},
                             headers={"Authorization": "Bearer " + key})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(SEEN, [])                                             # nothing left the server

    def test_fallback_metering_and_encrypted_key(self):
        h = self.setup_gateway()
        self.assertEqual(self.client.get("/api/ai/v1/models", headers=h).get_json()["data"][0]["id"], "tiny-model")
        r = self.client.post("/api/ai/v1/chat/completions", headers=h,
                             json={"model": "tiny-model", "messages": [{"role": "user", "content": "hello"}], "max_tokens": 99999})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["choices"][0]["message"]["content"], "Fix: set PORT.")
        self.assertEqual(SEEN[-1]["auth"], "Bearer sk-local-123")
        self.assertEqual(SEEN[-1]["body"]["max_tokens"], 2048)                  # output tokens capped
        conn = connect(self.app.config["DATABASE"])
        rows = conn.execute("SELECT status, prompt_tokens, completion_tokens, cost_micro FROM ai_usage ORDER BY id").fetchall()
        stored = conn.execute("SELECT api_key_enc FROM ai_providers WHERE name = 'local'").fetchone()[0]
        conn.close()
        self.assertEqual([r["status"] for r in rows], ["error 500", "ok"])     # the failing provider was tried first
        self.assertEqual((rows[1]["prompt_tokens"], rows[1]["completion_tokens"], rows[1]["cost_micro"]), (100, 20, 80000))
        self.assertNotIn("sk-local-123", stored)
        self.assertNotIn("sk-local-123", json.dumps(self.adm("get", "/api/admin/ai").get_json()))
        self.assertEqual(self.adm("post", "/api/admin/ai/providers/2/check").get_json()["available"], ["tiny-model"])

    def test_streaming_is_proxied_and_metered(self):
        h = self.setup_gateway()
        self.adm("patch", "/api/admin/ai/providers/1", {"enabled": False})
        r = self.client.post("/api/ai/v1/chat/completions", headers=h,
                             json={"stream": True, "messages": [{"role": "user", "content": "hi"}]})
        body = r.get_data(as_text=True)
        self.assertEqual(r.mimetype, "text/event-stream")
        self.assertIn("Hello", body)
        self.assertIn("[DONE]", body)
        conn = connect(self.app.config["DATABASE"])
        row = conn.execute("SELECT prompt_tokens, completion_tokens, estimated FROM ai_usage").fetchone()
        conn.close()
        self.assertEqual(tuple(row), (7, 2, 0))

    def test_keys_limits_and_budget(self):
        h = self.setup_gateway()
        msg = {"messages": [{"role": "user", "content": "hi"}]}
        self.assertEqual(self.client.post("/api/ai/v1/chat/completions", json=msg).status_code, 401)      # session is not enough
        self.assertEqual(self.client.post("/api/ai/v1/chat/completions", json=msg,
                                          headers={"Authorization": "Bearer csai_nope"}).status_code, 401)
        self.assertEqual(self.client.post("/api/ai/v1/chat/completions", json=msg, headers=h).status_code, 200)
        self.app.config.update(AI_TOKENS={"hobby": 50})
        r = self.client.post("/api/ai/v1/chat/completions", json=msg, headers=h)
        self.assertEqual(r.status_code, 402)
        self.assertIn("tokens", r.get_json()["error"]["message"])
        self.app.config.update(AI_TOKENS={}, AI_MONTHLY_BUDGET_USD=0.01)
        self.assertEqual(self.client.post("/api/ai/v1/chat/completions", json=msg, headers=h).status_code, 402)
        self.app.config.update(AI_MONTHLY_BUDGET_USD=0)
        kid = self.client.get("/api/projects/web-app/ai").get_json()["keys"][0]["id"]
        self.assertEqual(self.call("delete", f"/api/projects/web-app/ai/keys/{kid}").status_code, 200)
        self.assertEqual(self.client.post("/api/ai/v1/chat/completions", json=msg, headers=h).status_code, 401)

    def test_assist_sends_redacted_context_not_secrets(self):
        self.setup_gateway()
        self.call("post", "/api/projects/web-app/env", {"key": "DB_PASSWORD", "value": "hunter2-very-secret", "secret": True})
        dep = self.wait(self.call("post", "/api/projects/web-app/deploy").get_json()["deployment"]["id"])
        conn = connect(self.app.config["DATABASE"])
        conn.execute("INSERT INTO deploy_logs (deployment_id, ts, level, stage, line) VALUES (?, '2026-01-01', 'error', 'build', ?)",
                     (dep["id"], "Error: connect failed with password hunter2-very-secret"))
        conn.commit()
        conn.close()
        r = self.call("post", "/api/projects/web-app/ai/assist", {"task": "explain_failure", "deployment_id": dep["id"]})
        self.assertEqual(r.get_json()["ai"]["answer"], "Fix: set PORT.")
        sent = json.dumps(SEEN[-1]["body"])
        self.assertIn("connect failed", sent)
        self.assertNotIn("hunter2-very-secret", sent)
        self.assertEqual(self.call("post", "/api/projects/web-app/ai/assist", {"task": "nope"}).status_code, 422)
