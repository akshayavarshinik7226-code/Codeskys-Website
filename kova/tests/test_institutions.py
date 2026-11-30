"""Institutions: staff roles, bulk CSV onboarding, cohort plans, assignments, verified submissions, reviews, reports."""
import csv
import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kova.db import connect
from kova.users import create_user

from .base import ADMIN, STUDENT
from .test_platform import PlatformCase

PW = "staff-pass-1234567"


class _Ok(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


class Institutions(PlatformCase):
    def setUp(self):
        super().setUp()
        self.app.config["MONITOR_ALLOW_PRIVATE"] = True
        conn = connect(self.app.config["DATABASE"])
        self.ids = {n: create_user(conn, f"{n}@example.test", n.title(), PW) for n in ("ines", "rev", "other")}
        conn.close()
        self.c = {}
        for n in self.ids:
            self.c[n] = self.app.test_client()
            self.login(f"{n}@example.test", PW, client=self.c[n])
        self.admin = self.app.test_client()
        self.login(ADMIN[0], ADMIN[2], client=self.admin)
        self.inst = self.req("admin", "post", "/api/institutions", {"name": "City College"}).get_json()["institution"]
        for n, role in (("ines", "admin"), ("rev", "reviewer")):
            r = self.req("admin", "post", f"/api/institutions/{self.inst['id']}/staff", {"email": f"{n}@example.test", "role": role})
            self.assertEqual(r.status_code, 201, r.get_json())

    def req(self, who, method, path, payload=None, **kw):
        c = {"admin": self.admin, "student": self.client}.get(who) or self.c[who]
        return getattr(c, method)(path, json=payload if payload is not None else {}, headers={"X-CSRF-Token": self.csrf(c)}, **kw)

    def cohort(self, **extra):
        r = self.req("ines", "post", f"/api/institutions/{self.inst['id']}/cohorts", {"name": "Batch 2026"} | extra)
        self.assertEqual(r.status_code, 201, r.get_json())
        return r.get_json()["cohort"]["id"]

    def test_only_platform_admins_create_institutions_and_staff_boundaries(self):
        self.assertEqual(self.req("ines", "post", "/api/institutions", {"name": "Mine"}).status_code, 403)
        self.assertEqual(self.req("other", "get", f"/api/institutions/{self.inst['id']}").status_code, 404)
        self.assertEqual(self.req("rev", "get", f"/api/institutions/{self.inst['id']}").get_json()["institution"]["my_role"], "reviewer")
        self.assertEqual(self.req("rev", "post", f"/api/institutions/{self.inst['id']}/cohorts", {"name": "X1"}).status_code, 404)
        self.assertEqual(self.req("ines", "post", f"/api/institutions/{self.inst['id']}/cohorts",
                                  {"name": "Paid", "plan": "pro", "ends_at": "2030-01-01"}).status_code, 403)

    def test_bulk_import_creates_and_adds_students(self):
        cid = self.cohort()
        text = "name,email\nSam,%s\nNew Person,new1@example.test\n=evil,=bad\n,new2@example.test\nAda,%s\n" % (STUDENT[0], ADMIN[0])
        r = self.req("ines", "post", f"/api/cohorts/{cid}/students/import", {"csv": text}).get_json()
        self.assertEqual(r["added"], 3)
        self.assertEqual(sorted(x["email"] for x in r["created"]), ["new1@example.test", "new2@example.test"])
        self.assertEqual(len(r["skipped"]), 2)                       # invalid email + administrator
        self.assertIn("user", self.login("new1@example.test", r["created"][0]["temporary_password"],
                                         client=self.app.test_client()).get_json())
        again = self.req("ines", "post", f"/api/cohorts/{cid}/students/import", {"csv": text}).get_json()
        self.assertEqual((again["added"], again["created"]), (0, []))
        self.assertEqual(self.req("ines", "post", f"/api/cohorts/{cid}/students/import", {"csv": "x,y\n1,2"}).status_code, 422)
        big = "email\n" + "\n".join(f"s{i}@example.test" for i in range(1001))
        self.assertEqual(self.req("ines", "post", f"/api/cohorts/{cid}/students/import", {"csv": big}).status_code, 413)

    def test_cohort_plan_applies_until_the_cohort_ends(self):
        r = self.req("admin", "post", f"/api/institutions/{self.inst['id']}/cohorts",
                     {"name": "Sponsored", "plan": "pro", "ends_at": "2099-06-30"})
        cid = r.get_json()["cohort"]["id"]
        out = self.req("ines", "post", f"/api/cohorts/{cid}/students/import", {"csv": f"email\n{STUDENT[0]}\n"}).get_json()
        self.assertEqual(out["plans_applied"], 1)
        conn = connect(self.app.config["DATABASE"])
        row = conn.execute("SELECT plan, plan_expires_at FROM users WHERE id = ?", (self.student_id,)).fetchone()
        conn.close()
        self.assertEqual((row["plan"], row["plan_expires_at"][:10]), ("pro", "2099-06-30"))

    def test_submission_is_verified_reviewed_and_reported(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Ok)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        cid = self.cohort()
        self.req("ines", "post", f"/api/cohorts/{cid}/students/import", {"csv": f"email\n{STUDENT[0]}\n"})
        aid = self.req("ines", "post", f"/api/cohorts/{cid}/assignments",
                       {"title": "Portfolio", "starter_repo_url": "https://github.com/acme/starter",
                        "due_at": "2099-01-01", "require_git": True}).get_json()["assignment"]["id"]
        self.as_student()
        mine = self.client.get("/api/my/assignments").get_json()["assignments"]
        self.assertEqual([(a["title"], a["institution"], a["submission"]) for a in mine], [("Portfolio", "City College", None)])
        r = self.create()
        dep = self.wait(r.get_json()["deployment_id"])
        conn = connect(self.app.config["DATABASE"])
        conn.execute("UPDATE deployments SET url = ?, commit_sha = ? WHERE id = ?",
                     (f"http://127.0.0.1:{server.server_address[1]}/", "a" * 40, dep["id"]))
        conn.commit()
        conn.close()
        self.assertEqual(self.req("student", "post", f"/api/assignments/{aid}/submit", {"project": "nope"}).status_code, 404)
        s = self.req("student", "post", f"/api/assignments/{aid}/submit", {"project": "web-app"}).get_json()["submission"]
        self.assertEqual(s["status"], "verified", s["verification"])
        checks = s["verification"]["checks"]
        self.assertTrue(checks["live"]["ok"] and checks["responds"]["ok"] and checks["commit"]["ok"] and checks["git"]["ok"])
        self.assertFalse(s["late"])
        # reviewer: read-only access to the submitted project, nothing else
        self.assertEqual(self.req("rev", "get", "/api/projects/web-app").get_json()["project"]["my_role"], "viewer")
        self.assertEqual(self.req("rev", "post", "/api/projects/web-app/deploy").status_code, 404)
        self.assertEqual(self.req("other", "get", "/api/projects/web-app").status_code, 404)
        subs = self.req("rev", "get", f"/api/assignments/{aid}/submissions").get_json()["submissions"]
        self.assertEqual(subs[0]["student"]["email"], STUDENT[0])
        self.assertEqual(self.req("other", "get", f"/api/assignments/{aid}/submissions").status_code, 404)
        self.assertEqual(self.req("rev", "post", f"/api/submissions/{s['id']}/review",
                                  {"state": "approved", "grade": "A", "note": "Nice"}).status_code, 200)
        self.assertEqual(self.req("student", "post", f"/api/assignments/{aid}/submit", {"project": "web-app"}).status_code, 409)
        report = self.req("rev", "get", f"/api/cohorts/{cid}/report.csv")
        rows = list(csv.reader(io.StringIO(report.get_data(as_text=True))))
        self.assertEqual(rows[1][:2], ["Sam Student", STUDENT[0]])
        self.assertEqual((rows[1][2], rows[1][3], rows[1][4], rows[1][-1]), ("verified", "approved", "A", "1/1"))
        self.assertTrue(any("reviewed" in n["title"] for n in self.client.get("/api/notifications").get_json()["notifications"]))

    def test_unverifiable_and_late_submissions(self):
        cid = self.cohort()
        self.req("ines", "post", f"/api/cohorts/{cid}/students/import", {"csv": f"email\n{STUDENT[0]}\n"})
        aid = self.req("ines", "post", f"/api/cohorts/{cid}/assignments",
                       {"title": "Late one", "due_at": "2000-01-01"}).get_json()["assignment"]["id"]
        self.as_student()
        self.create(deploy=False)
        s = self.req("student", "post", f"/api/assignments/{aid}/submit", {"project": "web-app"}).get_json()["submission"]
        self.assertEqual((s["status"], s["late"]), ("failed", True))
        self.assertFalse(s["verification"]["checks"]["live"]["ok"])
        # a student outside the cohort cannot submit or see it
        self.assertEqual(self.req("other", "post", f"/api/assignments/{aid}/submit", {"project": "web-app"}).status_code, 404)
        self.assertEqual(self.req("other", "get", "/api/my/assignments").get_json()["assignments"], [])

    def test_report_escapes_spreadsheet_formulas(self):
        cid = self.cohort()
        conn = connect(self.app.config["DATABASE"])
        uid = create_user(conn, "f@example.test", "=HYPERLINK(1)", PW)
        conn.execute("INSERT INTO cohort_students (cohort_id, user_id, added_at) VALUES (?,?,?)", (cid, uid, "2026-01-01"))
        conn.commit()
        conn.close()
        body = self.req("ines", "get", f"/api/cohorts/{cid}/report.csv").get_data(as_text=True)
        self.assertIn("'=HYPERLINK(1)", body)
