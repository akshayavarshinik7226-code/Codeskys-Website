"""Project licenses: the page, the proxy to the license server, and that secrets and keys never leak."""
import json
import logging
from datetime import datetime, timedelta, timezone
from unittest import mock

import requests

from .base import ADMIN, STUDENT, AppTestCase
from kova import licenses
from kova.db import connect
from kova.plans import paid_until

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
        licenses._sync["at"] = 0.0
        self.login(STUDENT[0], STUDENT[2])
        self.account = {"id": str(self.student_id), "email": STUDENT[0], "plan_until": 0}

    def db(self, sql, *args):
        conn = connect(self.app.config["DATABASE"])
        try:
            rows = conn.execute(sql, args).fetchall()
            conn.commit()
            return rows
        finally:
            conn.close()

    def hub(self, *replies):
        p = mock.patch.object(licenses.requests, "request", side_effect=list(replies))
        self.addCleanup(p.stop)
        return p.start()

    def act(self, action, url=URL, client=None, **more):
        if action in ("check", "issue"):
            more.setdefault("github", "https://github.com/sam/my-project")
        return self.post(f"/api/license/{action}", {"url": url, **more}, client=client)

    def test_the_repository_is_mandatory_and_kept_for_new_project(self):
        hub = self.hub(Reply({"license_key": KEY, "license_id": "L-1"}))
        for wrong in ("", "https://gitlab.com/sam/x", "not a link"):
            self.assertEqual(self.act("issue", github=wrong).status_code, 422, wrong)
        self.assertEqual(hub.call_count, 0)
        self.assertEqual(self.act("issue", github="github.com/sam/my-project.git").status_code, 200)
        self.assertNotIn("github", hub.call_args.kwargs["json"])
        self.assertEqual([tuple(r) for r in self.db("SELECT live_url, github_url FROM project_links")], [(URL, "https://github.com/sam/my-project")])

    def test_page_opens_without_an_account_and_reveals_nothing(self):
        visitor = self.app.test_client()
        r = visitor.get("/license")
        self.assertEqual(r.status_code, 200)
        self.assertIn('href="/login?next=/license"', r.get_data(as_text=True))
        self.assertNotIn('<div id="license">', r.get_data(as_text=True))
        self.assertIn('<div id="license">', self.client.get("/license").get_data(as_text=True))
        html = r.get_data(as_text=True)
        self.assertIn("Project license", html)
        for hidden in (SECRET, "hub.example.com", "PORTAL", "Hub"):
            self.assertNotIn(hidden, html)
        self.assertIn('href="/license"', visitor.get("/").get_data(as_text=True))

    def test_check_issue_confirm(self):
        lines = [{"text": t, "ok": True} for t in ("Project detected", "Team pass fetched successfully", "Server connection active", "Project verified")]
        m = self.hub(Reply({"ok": True, "lines": lines}), Reply({"license_key": KEY, "license_id": "LIC-1", "existing": False}),
                     Reply({"ok": True, "message": "License active", "license_id": "LIC-1", "until": 1893456000}), Reply({"license_id": "LIC-2", "existing": True}))
        self.assertEqual(self.act("check").get_json()["lines"], lines)
        self.assertEqual(self.act("issue").get_json()["license_key"], KEY)
        done = self.act("confirm").get_json()
        self.assertEqual((done["message"], done["until"][:10]), ("License active", "2030-01-01"))
        again = self.act("issue").get_json()                    # second project: the person already has a key
        self.assertEqual((again["existing"], again["license_key"]), (True, None))
        call = m.call_args_list[0]
        self.assertEqual(call.args, ("POST", "https://hub.example.com/partner/check"))
        self.assertEqual(call.kwargs["headers"], {"x-portal-secret": SECRET, "x-client-ip": "127.0.0.1"})
        self.assertFalse(call.kwargs["allow_redirects"])       # the secret never follows a redirect to another address
        self.assertEqual(call.kwargs["json"], {"url": URL, "account": self.account})

    def test_the_three_variables_are_passed_on_and_never_kept(self):
        values = {"team_pass": "TP-PASS1234", "server_code": "QX7", "secret_key": "Abcd1234"}
        m = self.hub(Reply({"ok": False, "variable": "SERVER_CODE", "message": "SERVER_CODE does not match"}), Reply({"ok": True}), Reply({"license_key": KEY}))
        for name in values:
            self.assertEqual(self.act("connect", **{**values, name: ""}).status_code, 422)
        self.assertEqual(m.call_count, 0)
        r = self.act("connect", **values).get_json()
        self.assertEqual((r["ok"], r["variable"]), (False, "SERVER_CODE"))
        self.assertTrue(self.act("connect", **values).get_json()["ok"])
        self.assertEqual(m.call_args.kwargs["json"], {"url": URL, "account": self.account, **values})
        self.assertEqual(self.act("recover").status_code, 422)
        self.assertEqual(self.act("recover", secret_key="Abcd1234").get_json()["license_key"], KEY)
        dump = "\n".join(str(tuple(row)) for t in ("audit_log", "project_links", "settings", "rate_limits") for row in self.db(f"SELECT * FROM {t}"))
        for hidden in (*values.values(), KEY):
            self.assertNotIn(hidden, dump)

    def test_the_guide_is_public_and_readable_without_scripts(self):
        visitor = self.app.test_client()
        page, text = visitor.get("/help/license").get_data(as_text=True), visitor.get("/help/license.md")
        self.assertEqual(text.content_type, "text/markdown; charset=utf-8")
        for part in ("TEAM_PASS", "SERVER_CODE", "SECRET_KEY", "PROJECT_LICENSE_KEY", "Initialize project", "Save and connect", "Troubleshooting"):
            self.assertIn(part, page)
            self.assertIn(part, text.get_data(as_text=True))
        for link in ("https://chatgpt.com/?q=", "https://claude.ai/new?q="):
            address = page.split('href="' + link)[1].split('"')[0]
            self.assertLess(len(link + address), 2000)
            self.assertIn("PROJECT_LICENSE_KEY", address)
        self.assertNotIn("Hub", page.replace("GitHub", ""))
        self.assertNotIn("{base}", page + text.get_data(as_text=True))
        self.assertIn("/help/license.md", visitor.get("/llms.txt").get_data(as_text=True))
        self.assertIn("Sitemap:", visitor.get("/robots.txt").get_data(as_text=True))
        self.assertIn("/help/license</loc>", visitor.get("/sitemap.xml").get_data(as_text=True))
        self.assertIn('href="/help/license"', visitor.get("/license").get_data(as_text=True))
        part = visitor.get("/help/license?part=1").get_data(as_text=True)              # inside the application: Account menu > AI Assistant
        self.assertIn('id="copy-guide"', part)
        self.assertNotIn("<html", part)
        other = visitor.get("/help/github").get_data(as_text=True)
        self.assertIn("Only select repositories", other)
        self.assertIn("Paste a URL", visitor.get("/help/github.md").get_data(as_text=True))
        self.assertEqual((visitor.get("/help/other").status_code, visitor.get("/help/other.md").status_code), (404, 404))
        self.assertNotIn("{install}", other)
        self.assertIn('label: "AI Assistant"', self.client.get("/static/js/app.js").get_data(as_text=True))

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
        m = self.hub(Reply({"code": "4821", "minutes": 10}), Reply({"license_key": KEY}))
        r = self.act("recover-code")
        self.assertEqual(r.get_json(), {"sent": True, "email": STUDENT[0], "minutes": 10})
        self.assertNotIn("4821", r.get_data(as_text=True))
        mail = self.app.config["MAIL_OUTBOX"][-1]
        self.assertEqual(mail["to"], STUDENT[0])          # always the signed-in account, whatever the license server says
        self.assertIn("4821", mail["text"])
        for bad in ("", "482", "48210", "abcd"):
            self.assertEqual(self.act("recover-finish", code=bad).status_code, 422)
        self.assertEqual(self.act("recover-finish", code="4821").get_json()["license_key"], KEY)
        self.assertEqual(m.call_args_list[1].args[1], "https://hub.example.com/partner/recover/finish")
        self.assertEqual(m.call_args_list[1].kwargs["json"], {"url": URL, "code": "4821", "account": self.account})
        conn = connect(self.app.config["DATABASE"])
        dump = "\n".join(conn.iterdump())
        conn.close()
        for hidden in ("4821", KEY):
            self.assertNotIn(hidden, dump)

    def test_email_problem_is_reported_without_the_code(self):
        self.hub(Reply({"code": "4821", "minutes": 10}))
        with mock.patch("kova.mailer.send_mail", side_effect=__import__("kova.mailer").mailer.MailFailed("x")):
            r = self.act("recover-code")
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
        for action in licenses.ACTIONS:
            self.assertEqual(self.act(action, client=self.app.test_client()).status_code, 401)
        self.assertEqual(self.app.test_client().get("/api/license/account").status_code, 401)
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
        self.act("recover", secret_key="Abcd1234")
        conn = connect(self.app.config["DATABASE"])
        row = conn.execute("SELECT * FROM audit_log WHERE action = 'license.recover'").fetchone()
        conn.close()
        self.assertEqual((row["actor_id"], row["target"], row["detail"]), (self.student_id, URL, "inactive"))
        self.assertNotIn("key", json.dumps(dict(row)))

    # ------------------------------------------------------------ the license follows the plan
    def paid(self, days):
        until = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat(timespec="seconds")
        self.db("UPDATE users SET hosting_until = ? WHERE id = ?", until, self.student_id)
        return until

    def test_plan_end_date(self):
        user = lambda: self.db("SELECT * FROM users WHERE id = ?", self.student_id)[0]  # noqa: E731
        self.assertEqual(paid_until(user()), (0, ""))                          # free
        until = self.paid(30)
        end = datetime.fromisoformat(until).timestamp()
        self.assertEqual(paid_until(user()), (int(end + 86400), until))        # paid hosting, with its 24-hour grace
        self.paid(-2)
        self.assertEqual(paid_until(user()), (0, ""))                          # ended
        self.db("UPDATE users SET hosting_until = '2126-01-01T00:00:00+00:00' WHERE id = ?", self.student_id)
        self.assertGreater(paid_until(user())[0], 4e9)                         # lifetime
        self.assertEqual(paid_until(user())[1], "")
        self.db("UPDATE users SET hosting_until = NULL, plan = 'pro', plan_expires_at = NULL WHERE id = ?", self.student_id)
        self.assertGreater(paid_until(user())[0], 4e9)                         # set by an administrator without an end date
        self.assertGreater(paid_until(self.db("SELECT * FROM users WHERE id = ?", self.admin_id)[0])[0], 4e9)

    def test_account_panel(self):
        self.hub(Reply({"linked": False}))
        self.assertEqual(self.client.get("/api/license/account").get_json(), {"linked": False, "plan": False})
        until = self.paid(30)
        sent = int(datetime.fromisoformat(until).timestamp()) + 86400
        p = {"license_id": "LIC-1", "url": URL, "project": "P", "status": "active"}
        m = self.hub(Reply({"linked": True, "active": True, "until": sent, "project_limit": 5, "projects": [{**p, "secret": "x"}]}))
        self.assertEqual(self.client.get("/api/license/account").get_json(),
                         {"linked": True, "plan": True, "active": True, "until": until, "project_limit": 5, "projects": [p]})
        self.assertEqual(m.call_args.kwargs["json"], {"account": {**self.account, "plan_until": sent}})

    def sync(self, *replies):
        m = self.hub(*replies)
        conn = connect(self.app.config["DATABASE"])
        try:
            return licenses.sync_plans(conn, dict(self.app.config), force=True), m
        finally:
            conn.close()

    def test_plan_changes_are_sent_for_license_holders_only(self):
        self.assertEqual(self.sync()[0], 0)                                    # nobody holds a license yet
        self.hub(Reply({"ok": True, "message": "License active", "license_id": "LIC-1", "until": 1}))
        self.act("confirm")
        self.assertEqual(self.sync()[0], 0)                                    # nothing changed since
        self.paid(30)
        self.assertEqual(self.sync(requests.ConnectionError())[0], 0)          # not reached: tried again next time
        n, m = self.sync(Reply({"updated": 1}))
        row = m.call_args.kwargs["json"]["accounts"][0]
        self.assertEqual((n, m.call_args.args[1], row["id"]), (1, "https://hub.example.com/partner/plans", str(self.student_id)))
        self.assertGreater(row["plan_until"], 1e9)
        self.assertEqual(self.sync()[0], 0)
        self.db("UPDATE users SET email = 'new@example.test' WHERE id = ?", self.student_id)
        self.assertEqual(self.sync(Reply({"updated": 1}))[1].call_args.kwargs["json"]["accounts"][0]["email"], "new@example.test")

    def test_a_plan_that_ended_is_remembered_for_the_renewal(self):
        self.hub(Reply({"error": {"code": "inactive", "message": "Your license is no longer active"}}, 403))
        self.act("confirm")
        self.paid(30)
        self.assertEqual(self.sync(Reply({"updated": 1}))[0], 1)

    def test_the_job_worker_sends_plan_changes(self):
        from kova.jobs import sweep
        with mock.patch("kova.licenses.sync_plans") as m:
            conn = connect(self.app.config["DATABASE"])
            sweep(conn, dict(self.app.config))
            conn.close()
        m.assert_called_once()

    def test_login_returns_only_to_the_license_page(self):
        self.assertEqual(self.client.get("/login?next=/license").headers["Location"], "/license")
        for bad in ("https://evil.example", "//evil.example", "/admin"):
            self.assertEqual(self.client.get("/login?next=" + bad).headers["Location"], "/")
