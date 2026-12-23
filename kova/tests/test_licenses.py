"""Project licenses: the page, the proxy to the license server, and that secrets and keys never leak."""
import json
import logging
from unittest import mock

import requests

from .base import ADMIN, STUDENT, AppTestCase
from kova import licenses
from kova.db import connect

SECRET, KEY = "portal-secret-for-tests-0123", "ABCD-EFGH-JKLM-NPQR"
URL = "https://my-project.example.com"


class Reply:
    def __init__(self, data, status=200):
        self.status_code, self._data = status, data

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


class LicenseTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.app.config.update(HUB_URL="https://hub.example.com", PORTAL_SECRET=SECRET)
        licenses._health.clear()

    def hub(self, *replies):
        p = mock.patch.object(licenses.requests, "request", side_effect=list(replies))
        self.addCleanup(p.stop)
        return p.start()

    def act(self, action, url=URL, client=None, **more):
        return self.post(f"/api/license/{action}", {"url": url, **more}, client=client)

    def test_page_opens_without_an_account_and_reveals_nothing(self):
        r = self.client.get("/license")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("Project license", html)
        for hidden in (SECRET, "hub.example.com", "PORTAL", "Hub"):
            self.assertNotIn(hidden, html)
        self.assertIn('href="/license"', self.client.get("/").get_data(as_text=True))

    def test_check_issue_confirm(self):
        lines = [{"text": t, "ok": True} for t in ("Project detected", "Team pass fetched successfully", "Server connection active", "Project verified")]
        m = self.hub(Reply({"ok": True, "lines": lines}), Reply({"license_key": KEY, "license_id": "LIC-1", "existing": False}),
                     Reply({"ok": True, "message": "License active", "license_id": "LIC-1"}), Reply({"license_id": "LIC-2", "existing": True}))
        self.assertEqual(self.act("check").get_json()["lines"], lines)
        self.assertEqual(self.act("issue").get_json()["license_key"], KEY)
        self.assertEqual(self.act("confirm").get_json()["message"], "License active")
        again = self.act("issue").get_json()                    # second project: the person already has a key
        self.assertEqual((again["existing"], again["license_key"]), (True, None))
        call = m.call_args_list[0]
        self.assertEqual(call.args, ("POST", "https://hub.example.com/partner/check"))
        self.assertEqual(call.kwargs["headers"], {"x-portal-secret": SECRET, "x-client-ip": "127.0.0.1"})
        self.assertFalse(call.kwargs["allow_redirects"])       # the secret never follows a redirect to another address
        self.assertEqual(call.kwargs["json"], {"url": URL})

    def test_keys_are_never_stored(self):
        self.hub(Reply({"license_key": KEY, "license_id": "LIC-1"}))
        r = self.act("issue")
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        conn = connect(self.app.config["DATABASE"])
        dump = "\n".join(conn.iterdump())
        conn.close()
        self.assertNotIn(KEY, dump)
        self.assertIn("license.issue", dump)

    def test_lost_key_needs_the_emailed_code(self):
        m = self.hub(Reply({"email": "priya@example.com", "code": "4821", "hint": "pr***@example.com", "minutes": 10}), Reply({"license_key": KEY}))
        r = self.act("recover")
        self.assertEqual(r.get_json(), {"sent": True, "hint": "pr***@example.com", "minutes": 10})
        self.assertNotIn("4821", r.get_data(as_text=True))
        mail = self.app.config["MAIL_OUTBOX"][-1]
        self.assertEqual(mail["to"], "priya@example.com")
        self.assertIn("4821", mail["text"])
        for bad in ("", "482", "48210", "abcd"):
            self.assertEqual(self.act("recover-finish", code=bad).status_code, 422)
        self.assertEqual(self.act("recover-finish", code="4821").get_json()["license_key"], KEY)
        self.assertEqual(m.call_args_list[1].args[1], "https://hub.example.com/partner/recover/finish")
        self.assertEqual(m.call_args_list[1].kwargs["json"], {"url": URL, "code": "4821"})
        conn = connect(self.app.config["DATABASE"])
        dump = "\n".join(conn.iterdump())
        conn.close()
        for hidden in ("4821", "priya@example.com", KEY):
            self.assertNotIn(hidden, dump)

    def test_email_problem_is_reported_without_the_code(self):
        self.hub(Reply({"email": "priya@example.com", "code": "4821", "hint": "pr***@example.com", "minutes": 10}))
        with mock.patch("kova.mailer.send_mail", side_effect=__import__("kova.mailer").mailer.MailFailed("x")):
            r = self.act("recover")
        self.assertEqual(r.status_code, 503)
        self.assertNotIn("4821", r.get_data(as_text=True))

    def test_messages_of_the_license_server_are_shown_exactly(self):
        for status, code, text in ((403, "invalid_key", "Project validation incomplete"), (403, "unknown_source", "Server authentication failed"),
                                   (403, "inactive", "Your license is no longer active"), (429, "locked", "Too many wrong attempts. Try again in 30 minutes.")):
            self.hub(Reply({"error": {"code": code, "message": text}}, status))
            r = self.act("confirm")
            self.assertEqual((r.status_code, r.get_json()["error"], r.get_json()["code"]), (status, text, code))

    def test_problems_are_neutral_and_never_sign_people_out(self):
        for reply in (requests.ConnectionError("https://hub.example.com " + SECRET), requests.Timeout(), Reply(ValueError()), Reply({}, 500), Reply({}, 302),
                      Reply({"error": {"code": "unauthorized", "message": "Portal secret required"}}, 401), Reply([])):
            self.hub(reply)
            with self.assertLogs(self.app.logger, logging.WARNING) as logs:
                r = self.act("check")
            self.assertEqual((r.status_code, r.get_json()["error"]), (503, licenses.UNAVAILABLE))
            self.assertNotIn(SECRET, "".join(logs.output))

    def test_not_set_up(self):
        for over in ({"HUB_URL": ""}, {"HUB_URL": "http://hub.example.com"}, {"PORTAL_SECRET": "short"}):
            self.app.config.update(HUB_URL="https://hub.example.com", PORTAL_SECRET=SECRET)
            self.app.config.update(over)
            licenses._health.clear()
            m = self.hub()
            self.assertEqual(self.client.get("/api/license/health").get_json(), {"available": False})
            self.assertEqual(self.act("check").status_code, 503)
            m.assert_not_called()
        self.login(ADMIN[0], ADMIN[2])
        self.assertIn("PORTAL_SECRET", self.client.get("/api/license/health").get_json()["reason"])

    def test_health_is_checked_once_a_minute(self):
        m = self.hub(Reply({"ok": True}))
        self.assertEqual([self.client.get("/api/license/health").get_json() for _ in range(3)], [{"available": True}] * 3)
        m.assert_called_once()

    def test_input_and_protection(self):
        m = self.hub()
        self.assertEqual(self.act("check", "").status_code, 422)
        self.assertEqual(self.act("check", "x" * 301).status_code, 422)
        self.assertEqual(self.act("delete").status_code, 404)
        self.assertEqual(self.client.post("/api/license/check", json={"url": URL}).status_code, 403)     # no CSRF token
        m.assert_not_called()

    def test_rate_limit_and_busy(self):
        with mock.patch.object(licenses, "CALLS_PER_HOUR", 2):
            self.hub(*[Reply({"ok": False, "lines": []})] * 3)
            self.assertEqual([self.act("check").status_code for _ in range(3)], [200, 200, 429])
        with mock.patch.object(licenses, "_slots", mock.Mock(acquire=lambda blocking: False)):
            conn = connect(self.app.config["DATABASE"]); conn.execute("DELETE FROM rate_limits"); conn.commit(); conn.close()
            self.assertEqual((self.act("check").status_code, self.act("check").get_json()["error"]), (503, licenses.BUSY))

    def test_project_menu_has_the_license_page(self):
        self.login(STUDENT[0], STUDENT[2])
        self.assertIn("js/license.js", self.client.get("/").get_data(as_text=True))
        js = self.client.get("/static/js/app.js").get_data(as_text=True)
        self.assertIn('["license", "License"]', js)

    def test_audit_records_the_person_and_the_result(self):
        self.login(STUDENT[0], STUDENT[2])
        self.hub(Reply({"error": {"code": "inactive", "message": "Your license is no longer active"}}, 403))
        self.act("recover")
        conn = connect(self.app.config["DATABASE"])
        row = conn.execute("SELECT * FROM audit_log WHERE action = 'license.recover'").fetchone()
        conn.close()
        self.assertEqual((row["actor_id"], row["target"], row["detail"]), (self.student_id, URL, "inactive"))
        self.assertNotIn("key", json.dumps(dict(row)))
