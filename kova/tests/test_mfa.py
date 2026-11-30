"""Two-step sign-in (TOTP + recovery codes) and server-side session records."""
import base64
import time
import unittest

from kova import mfa

from .base import ADMIN, STUDENT, AppTestCase


class Totp(unittest.TestCase):
    def test_rfc6238_sha1_vectors(self):
        # RFC 6238 appendix B, SHA-1 key "12345678901234567890", 8 digits -> last 6 digits here.
        secret = base64.b32encode(b"12345678901234567890").decode()
        for t, expected in ((59, "94287082"), (1111111109, "07081804"), (1234567890, "89005924"),
                            (2000000000, "69279037")):
            self.assertEqual(mfa.totp(secret, t // 30), expected[-6:])

    def test_window_and_format(self):
        s = mfa.new_secret()
        now = 1_700_000_000
        self.assertEqual(mfa.match_step(s, mfa.totp(s, now // 30 - 1), now), now // 30 - 1)
        self.assertIsNone(mfa.match_step(s, mfa.totp(s, now // 30 - 3), now))
        self.assertIsNone(mfa.match_step(s, "12345", now))
        self.assertIsNone(mfa.match_step(s, "abcdef", now))


class Flow(AppTestCase):
    def code(self, secret, offset=0):
        return mfa.totp(secret, int(time.time() // 30) + offset)

    def enrol(self):
        self.login(STUDENT[0], STUDENT[2])
        r = self.post("/api/account/mfa/setup").get_json()
        self.assertTrue(r["otpauth_uri"].startswith("otpauth://totp/"))
        self.assertEqual(self.post("/api/account/mfa/enable", {"code": "000000"}).status_code, 400)
        out = self.post("/api/account/mfa/enable", {"code": self.code(r["secret"])}).get_json()
        self.assertEqual(len(out["recovery_codes"]), 10)
        self.post("/api/auth/logout")
        return r["secret"], out["recovery_codes"]

    def test_login_needs_a_second_step_when_enabled(self):
        secret, _ = self.enrol()
        r = self.login(STUDENT[0], STUDENT[2])
        self.assertTrue(r.get_json()["mfa_required"])
        self.assertIsNone(self.client.get("/api/auth/me").get_json()["user"])         # not signed in yet
        self.assertEqual(self.client.get("/api/projects").status_code, 401)
        self.assertEqual(self.post("/api/auth/login/mfa", {"code": "123456"}).status_code, 400)
        # the step used at enrolment cannot be replayed; the next one works
        r = self.post("/api/auth/login/mfa", {"code": self.code(secret, 1)})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.client.get("/api/auth/me").get_json()["user"]["email"], STUDENT[0])

    def test_codes_cannot_be_replayed(self):
        secret, _ = self.enrol()
        code = self.code(secret, 1)
        self.login(STUDENT[0], STUDENT[2])
        self.assertEqual(self.post("/api/auth/login/mfa", {"code": code}).status_code, 200)
        self.post("/api/auth/logout")
        self.login(STUDENT[0], STUDENT[2])
        self.assertEqual(self.post("/api/auth/login/mfa", {"code": code}).status_code, 400)

    def test_recovery_codes_are_single_use(self):
        _, codes = self.enrol()
        self.login(STUDENT[0], STUDENT[2])
        self.assertEqual(self.post("/api/auth/login/mfa", {"code": codes[0].upper()}).status_code, 200)
        self.assertEqual(self.client.get("/api/account/mfa").get_json()["recovery_codes_left"], 9)
        self.post("/api/auth/logout")
        self.login(STUDENT[0], STUDENT[2])
        self.assertEqual(self.post("/api/auth/login/mfa", {"code": codes[0]}).status_code, 400)

    def test_too_many_wrong_codes_end_the_attempt(self):
        secret, _ = self.enrol()
        self.login(STUDENT[0], STUDENT[2])
        for _ in range(mfa.PENDING_ATTEMPTS - 1):
            self.assertEqual(self.post("/api/auth/login/mfa", {"code": "000000"}).status_code, 400)
        self.assertEqual(self.post("/api/auth/login/mfa", {"code": "000000"}).status_code, 401)
        self.assertEqual(self.post("/api/auth/login/mfa", {"code": self.code(secret, 1)}).status_code, 401)

    def test_disable_needs_password_and_code(self):
        secret, codes = self.enrol()
        self.login(STUDENT[0], STUDENT[2])
        self.post("/api/auth/login/mfa", {"code": self.code(secret, 1)})
        self.assertEqual(self.post("/api/account/mfa/disable", {"password": "wrong", "code": codes[1]}).status_code, 400)
        self.assertEqual(self.post("/api/account/mfa/disable", {"password": STUDENT[2], "code": "000000"}).status_code, 400)
        # step -1 is older than the step used to sign in: a replay
        self.assertEqual(self.post("/api/account/mfa/disable", {"password": STUDENT[2], "code": self.code(secret, -1)}).status_code, 400)
        self.assertEqual(self.post("/api/account/mfa/disable", {"password": STUDENT[2], "code": codes[1]}).status_code, 200)
        self.post("/api/auth/logout")
        self.assertIn("user", self.login(STUDENT[0], STUDENT[2]).get_json())

    def test_admin_reset_and_audit(self):
        self.enrol()
        admin = self.app.test_client()
        self.login(ADMIN[0], ADMIN[2], client=admin)
        r = self.post(f"/api/admin/users/{self.student_id}/mfa/reset", client=admin)
        self.assertTrue(r.get_json()["had_mfa"])
        self.assertIn("user", self.login(STUDENT[0], STUDENT[2]).get_json())
        self.assertEqual(self.post(f"/api/admin/users/{self.admin_id}/mfa/reset").status_code, 403)

    def test_secret_is_stored_encrypted(self):
        self.login(STUDENT[0], STUDENT[2])
        secret = self.post("/api/account/mfa/setup").get_json()["secret"]
        from kova.db import connect
        conn = connect(self.app.config["DATABASE"])
        stored = conn.execute("SELECT secret_enc FROM user_mfa").fetchone()[0]
        conn.close()
        self.assertNotIn(secret, stored)


class Sessions(AppTestCase):
    def test_list_and_revoke_other_devices(self):
        other = self.app.test_client()
        self.login(STUDENT[0], STUDENT[2], client=other)
        self.login(STUDENT[0], STUDENT[2])
        rows = self.client.get("/api/account/sessions").get_json()["sessions"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(r["current"] for r in rows), 1)
        theirs = next(r for r in rows if not r["current"])
        self.assertEqual(self.client.delete(f"/api/account/sessions/{theirs['id']}",
                                            headers={"X-CSRF-Token": self.csrf()}).status_code, 200)
        self.assertIsNone(other.get("/api/auth/me").get_json()["user"])
        self.assertIsNotNone(self.client.get("/api/auth/me").get_json()["user"])

    def test_revoke_others_and_password_change(self):
        a, b = self.app.test_client(), self.app.test_client()
        for c in (a, b):
            self.login(STUDENT[0], STUDENT[2], client=c)
        self.login(STUDENT[0], STUDENT[2])
        self.assertEqual(self.post("/api/account/sessions/revoke-others").get_json()["revoked"], 2)
        self.assertIsNone(a.get("/api/auth/me").get_json()["user"])
        self.login(STUDENT[0], STUDENT[2], client=b)
        r = self.post("/api/account/password", {"current": STUDENT[2], "new": "A-new-Password-98765!"})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["other_sessions_ended"], 1)
        self.assertIsNone(b.get("/api/auth/me").get_json()["user"])
        self.assertIsNotNone(self.client.get("/api/auth/me").get_json()["user"])

    def test_logout_revokes_the_record_and_another_user_cannot_revoke(self):
        self.login(STUDENT[0], STUDENT[2])
        sid = self.client.get("/api/account/sessions").get_json()["sessions"][0]["id"]
        admin = self.app.test_client()
        self.login(ADMIN[0], ADMIN[2], client=admin)
        self.assertEqual(admin.delete(f"/api/account/sessions/{sid}", headers={"X-CSRF-Token": self.csrf(admin)}).status_code, 404)
        self.assertIsNotNone(self.client.get("/api/auth/me").get_json()["user"])
        with self.client.session_transaction() as s:
            cookie_sid = s["sid"]
        self.post("/api/auth/logout")
        with self.client.session_transaction() as s:       # replaying the old cookie after sign-out
            s["uid"], s["sid"] = self.student_id, cookie_sid
        self.assertIsNone(self.client.get("/api/auth/me").get_json()["user"])

    def test_cookies_from_before_session_records_keep_working(self):
        with self.client.session_transaction() as s:
            s["uid"] = self.student_id
        self.assertEqual(self.client.get("/api/auth/me").get_json()["user"]["email"], STUDENT[0])
        self.assertEqual(len(self.client.get("/api/account/sessions").get_json()["sessions"]), 1)
