"""Outgoing signed webhooks: delivery, signature, retries, SSRF guard and isolation."""
import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from kova import outhooks

from .test_platform import PlatformCase


class Receiver:
    def __init__(self, fail_first=0):
        self.requests, self.fail_first = [], fail_first
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append((dict(self.headers), body))
                code = 500 if len(outer.requests) <= outer.fail_first else 204
                self.send_response(code)
                self.end_headers()

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/hook"

    def close(self):
        self.server.shutdown()


class OutgoingWebhooks(PlatformCase):
    def setUp(self):
        super().setUp()
        self.app.config["WEBHOOK_ALLOW_PRIVATE"] = True
        self.recv = Receiver()
        self.addCleanup(self.recv.close)

    def drain_all(self):
        """Run every job now, including retries scheduled for later."""
        conn = self.app_conn()
        for _ in range(8):
            conn.execute("UPDATE jobs SET run_after = '2000-01-01T00:00:00+00:00' WHERE state = 'pending'")
            conn.commit()
            self.work()

    def test_deploy_events_are_signed_and_delivered(self):
        self.as_student()
        self.create(deploy=False)
        r = self.call("post", "/api/projects/web-app/webhooks", {"url": self.recv.url})
        self.assertEqual(r.status_code, 201, r.get_json())
        secret = r.get_json()["secret"]
        self.assertTrue(secret.startswith("whsec_"))
        listed = self.client.get("/api/projects/web-app/webhooks").get_json()
        self.assertNotIn(secret, json.dumps(listed))                          # shown once only
        dep = self.call("post", "/api/projects/web-app/deploy", {}).get_json()
        dep_id = (dep.get("deployment") or {}).get("id") or dep.get("deployment_id")
        self.wait(dep_id)
        self.drain_all()
        events = [h["X-Codeskys-Event"] for h, _ in self.recv.requests]
        self.assertEqual(events, ["deploy.started", "deploy.ready"])
        headers, body = self.recv.requests[-1]
        expected = "sha256=" + hmac.new(secret.encode(), headers["X-Codeskys-Timestamp"].encode() + b"." + body,
                                        hashlib.sha256).hexdigest()
        self.assertEqual(headers["X-Codeskys-Signature"], expected)
        data = json.loads(body)
        self.assertEqual(data["data"]["deployment"]["id"], dep_id)
        deliveries = self.client.get("/api/projects/web-app/webhooks/1/deliveries").get_json()["deliveries"]
        self.assertTrue(all(d["status"] == "delivered" for d in deliveries))

    def test_retries_then_succeeds_and_test_button(self):
        self.recv.fail_first = 2
        self.as_student()
        self.create(deploy=False)
        self.call("post", "/api/projects/web-app/webhooks", {"url": self.recv.url, "events": ["deploy.failed"]})
        r = self.call("post", "/api/projects/web-app/webhooks/1/test")
        self.assertEqual(r.status_code, 202)
        self.drain_all()
        d = self.client.get("/api/projects/web-app/webhooks/1/deliveries").get_json()["deliveries"][0]
        self.assertEqual((d["event"], d["status"], d["attempts"]), ("ping", "delivered", 3))

    def test_gives_up_after_max_attempts(self):
        self.recv.fail_first = 99
        self.as_student()
        self.create(deploy=False)
        self.call("post", "/api/projects/web-app/webhooks", {"url": self.recv.url})
        self.call("post", "/api/projects/web-app/webhooks/1/test")
        self.drain_all()
        d = self.client.get("/api/projects/web-app/webhooks/1/deliveries").get_json()["deliveries"][0]
        self.assertEqual((d["status"], d["attempts"]), ("failed", outhooks.MAX_ATTEMPTS))

    def test_ssrf_and_scheme_rules(self):
        self.app.config["WEBHOOK_ALLOW_PRIVATE"] = False
        for url in ("http://example.com/x", "https://127.0.0.1/x", "https://localhost/x", "https://10.0.0.5/",
                    "https://169.254.169.254/latest/meta-data", "https://[::1]/", "https://user:pw@example.com/",
                    "ftp://example.com", "https://192.168.1.1:8443/x", "https://0.0.0.0/"):
            with self.subTest(url=url), self.assertRaises(outhooks.HookError):
                outhooks.check_url(url)
        self.as_student()
        self.create(deploy=False)
        r = self.call("post", "/api/projects/web-app/webhooks", {"url": "https://127.0.0.1/hook"})
        self.assertEqual(r.status_code, 422)

    def test_delivery_rechecks_target_before_sending(self):
        self.as_student()
        self.create(deploy=False)
        self.call("post", "/api/projects/web-app/webhooks", {"url": self.recv.url})
        self.app.config["WEBHOOK_ALLOW_PRIVATE"] = False                 # e.g. DNS now points inside
        self.call("post", "/api/projects/web-app/webhooks/1/test")
        self.drain_all()
        self.assertEqual(self.recv.requests, [])
        d = self.client.get("/api/projects/web-app/webhooks/1/deliveries").get_json()["deliveries"][0]
        self.assertEqual(d["status"], "failed")

    def test_disable_events_filter_delete_and_isolation(self):
        self.as_student()
        self.create(deploy=False)
        self.call("post", "/api/projects/web-app/webhooks", {"url": self.recv.url, "events": ["deploy.failed"]})
        dep = self.call("post", "/api/projects/web-app/deploy", {}).get_json()
        self.wait((dep.get("deployment") or {}).get("id") or dep.get("deployment_id"))
        self.drain_all()
        self.assertEqual(self.recv.requests, [])                        # ready is not subscribed
        r = self.call("patch", "/api/projects/web-app/webhooks/1", {"is_active": False})
        self.assertFalse(r.get_json()["webhook"]["is_active"])
        from kova.db import connect
        from kova.users import create_user
        conn = connect(self.app.config["DATABASE"])
        create_user(conn, "eve@example.test", "Eve", "eve-password-12345", "student")
        conn.close()
        eve = self.app.test_client()
        self.login("eve@example.test", "eve-password-12345", client=eve)
        tok = self.csrf(eve)
        self.assertEqual(eve.get("/api/projects/web-app/webhooks").status_code, 404)
        self.assertEqual(eve.delete("/api/projects/web-app/webhooks/1", headers={"X-CSRF-Token": tok}).status_code, 404)
        self.assertEqual(self.call("delete", "/api/projects/web-app/webhooks/1").status_code, 200)
        self.assertEqual(self.client.get("/api/projects/web-app/webhooks").get_json()["webhooks"], [])


class SsrfExtra(PlatformCase):
    def test_cgnat_and_body_limit(self):
        with self.assertRaises(outhooks.HookError):
            outhooks.check_url("https://100.64.1.1/x")
        # One cap for every request body, large enough for the live ZIP upload limit (MAX_UPLOAD_MB).
        cap = self.app.config["MAX_CONTENT_LENGTH"]
        self.assertGreater(cap, max(self.app.config["MAX_UPLOAD_MB"], self.app.config["UPLOAD_MAX_MB"]) * 1024 * 1024)
        self.assertLessEqual(cap, (self.app.config["MAX_UPLOAD_MB"] + 16) * 1024 * 1024)


def _tls_server(hostname):
    """An HTTPS server on 127.0.0.1 whose certificate names ``hostname``; returns (server, ca_file, seen)."""
    import datetime
    import os
    import ssl
    import tempfile
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    folder = tempfile.mkdtemp()
    cert_file, key_file = os.path.join(folder, "c.pem"), os.path.join(folder, "k.pem")
    with open(cert_file, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key_file, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.headers["Host"], self.path, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_file, key_file)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, cert_file, seen


class PinnedDelivery(PlatformCase):
    """DNS rebinding: the connection must go to the address that was checked, with TLS for the name."""

    def test_connects_to_the_checked_address_and_verifies_the_host_name(self):
        server, ca, seen = _tls_server("hooks.example.test")
        self.addCleanup(server.shutdown)
        port = server.server_port
        r = outhooks.post_pinned(f"https://hooks.example.test:{port}/in?x=1", "127.0.0.1", b"{}",
                                 {"Content-Type": "application/json"}, timeout=5, ca_certs=ca)
        self.assertEqual(r.status_code, 204)
        self.assertEqual(seen, [(f"hooks.example.test:{port}", "/in?x=1", b"{}")])

    def test_a_certificate_for_another_name_is_refused(self):
        import requests
        server, ca, seen = _tls_server("other.example.test")
        self.addCleanup(server.shutdown)
        with self.assertRaises(requests.ConnectionError):
            outhooks.post_pinned(f"https://hooks.example.test:{server.server_port}/in", "127.0.0.1", b"{}",
                                 {}, timeout=5, ca_certs=ca)
        self.assertEqual(seen, [])

    def test_delivery_resolves_once_and_uses_that_address(self):
        """A rebinding DNS server answers public first, then 127.0.0.1: only the first answer is used."""
        from unittest import mock
        answers = iter([[(2, 1, 6, "", ("93.184.216.34", 443))], [(2, 1, 6, "", ("127.0.0.1", 443))]])
        self.app.config["WEBHOOK_ALLOW_PRIVATE"] = False
        self.as_student()
        self.create(deploy=False)
        with mock.patch("socket.getaddrinfo", side_effect=lambda *a, **k: next(answers)):
            r = self.call("post", "/api/projects/web-app/webhooks", {"url": "https://hooks.example.test/in"})
        self.assertEqual(r.status_code, 201, r.get_json())
        self.call("post", "/api/projects/web-app/webhooks/1/test")
        calls = []
        rebinding = iter([[(2, 1, 6, "", ("93.184.216.34", 443))], [(2, 1, 6, "", ("127.0.0.1", 443))]])
        with mock.patch("socket.getaddrinfo", side_effect=lambda *a, **k: next(rebinding)) as gai, \
                mock.patch.object(outhooks, "post_pinned",
                                  side_effect=lambda url, address, *a, **k: calls.append((url, address))
                                  or outhooks._Response(204)), \
                mock.patch("requests.post", side_effect=AssertionError("unpinned request")):
            self.work()
        self.assertEqual(calls, [("https://hooks.example.test/in", "93.184.216.34")])
        self.assertEqual(gai.call_count, 1)
