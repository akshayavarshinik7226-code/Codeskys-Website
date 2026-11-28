"""The app gate answers a WebSocket upgrade exactly as it answers the plain request (Streamlit, Socket.IO)."""
from unittest import mock

from tests.test_coolify_readiness import BASE, NOBEAT, PATCH, FakeCoolify, ReadinessCase, engine

WS = {"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
      "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="}


class AppGateWebSocketTests(ReadinessCase):
    def both(self, host):
        plain = self.client.get("/internal/app-gate", headers={"X-Forwarded-Host": host}).status_code
        ws = self.client.get("/internal/app-gate", headers={"X-Forwarded-Host": host, **WS}).status_code
        return plain, ws

    def test_live_app_websocket_passes(self):
        self.deploy(FakeCoolify())
        self.assertEqual(self.both(f"web-app.{BASE}"), (200, 200))

    def test_expired_app_websocket_refused(self):
        d = self.deploy(FakeCoolify())
        with mock.patch(PATCH, side_effect=FakeCoolify()):
            engine.expire_deployment(self.app_conn(), self.app.config, {"deployment_id": d["id"]}, NOBEAT)
        self.assertEqual(self.both(f"web-app.{BASE}"), (410, 410))

    def test_unknown_and_failed_hosts_websocket_refused(self):
        self.probe = lambda url, base="": (False, "HTTP 502")
        self.deploy(FakeCoolify())
        for host in (f"web-app.{BASE}", f"other.{BASE}", "web-app.evil.com", ""):
            self.assertEqual(self.both(host), (404, 404), host)
