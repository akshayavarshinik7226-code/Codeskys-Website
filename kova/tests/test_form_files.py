"""Form attachments (allow-list, caps, private download), notifications to project members, form.submitted events."""
import io
import json
from pathlib import Path

from kova import jobs
from kova.db import connect
from kova.users import create_user

from .base import STUDENT, AppTestCase


class FormFiles(AppTestCase):
    def setUp(self):
        super().setUp()
        self.app.config["MAIL_OUTBOX"] = []
        self.login(STUDENT[0], STUDENT[2])
        r = self.post("/api/projects", {"name": "Apply", "repo_url": "https://github.com/acme/apply",
                                        "framework": "static", "deploy": False})
        self.slug = r.get_json()["project"]["slug"]
        fields = [{"name": "name", "label": "Name", "type": "text", "required": True},
                  {"name": "cv", "label": "CV", "type": "file", "required": True, "accept": ["pdf", "docx"], "max_mb": 1}]
        r = self.post(f"/api/projects/{self.slug}/forms", {"name": "Jobs", "fields": fields,
                                                            "notify_emails": [STUDENT[0]]})
        self.assertEqual(r.status_code, 201, r.get_json())
        self.form = r.get_json()["form"]

    def submit(self, files=None, **data):
        form = {"name": "Ana"} | data
        for k, (name, content) in (files or {}).items():
            form[k] = (io.BytesIO(content), name)
        return self.app.test_client().post(self.form["endpoint"], data=form, content_type="multipart/form-data")

    def drain(self):
        return jobs.drain(self.app.config["DATABASE"], self.app.config)

    def test_upload_download_and_notification(self):
        r = self.submit({"cv": ("../../my cv.pdf", b"%PDF-1.4 hello")})
        self.assertEqual(r.status_code, 200, r.get_json())
        subs = self.client.get(f"/api/projects/{self.slug}/forms/{self.form['id']}/submissions").get_json()["submissions"]
        f = subs[0]["files"][0]
        self.assertEqual((f["filename"], f["size"]), ("my cv.pdf", 14))
        d = self.client.get(f["url"])
        self.assertEqual((d.status_code, d.data, d.mimetype), (200, b"%PDF-1.4 hello", "application/octet-stream"))
        self.assertIn("attachment", d.headers["Content-Disposition"])
        self.assertEqual(d.headers["X-Content-Type-Options"], "nosniff")
        stored = list((Path(self.app.config["INSTANCE_DIR"]) / "form-files").rglob("*"))
        self.assertTrue(all("cv" not in p.name for p in stored))            # random names on disk
        self.drain()
        mail = self.app.config["MAIL_OUTBOX"]
        self.assertEqual([m["to"] for m in mail], [STUDENT[0]])
        self.assertIn("Name: Ana", mail[0]["text"])
        self.assertIn("1 file(s) attached", mail[0]["text"])

    def test_refusals(self):
        self.assertEqual(self.submit({"cv": ("cv.exe", b"MZ")}).status_code, 422)
        self.assertEqual(self.submit({"cv": ("cv.pdf", b"x" * (1024 * 1024 + 1))}).status_code, 422)
        self.assertEqual(self.submit().status_code, 422)                    # required file missing
        self.assertEqual(self.submit({"cv": ("cv.pdf", b"")}).status_code, 422)
        big = self.app.test_client().post(self.form["endpoint"], data=b"x" * (3 * 1024 * 1024),
                                          content_type="application/octet-stream")
        self.assertEqual(big.status_code, 413)

    def test_other_people_cannot_download(self):
        self.submit({"cv": ("cv.pdf", b"%PDF secret")})
        url = self.client.get(f"/api/projects/{self.slug}/forms/{self.form['id']}/submissions").get_json()["submissions"][0]["files"][0]["url"]
        conn = connect(self.app.config["DATABASE"])
        create_user(conn, "eve@example.test", "Eve", "eve-pass-123456789", role="student")
        conn.close()
        eve = self.app.test_client()
        self.login("eve@example.test", "eve-pass-123456789", client=eve)
        self.assertEqual(eve.get(url).status_code, 404)
        self.assertEqual(self.app.test_client().get(url).status_code, 401)

    def test_notify_only_people_with_access(self):
        r = self.post(f"/api/projects/{self.slug}/forms", {"name": "Spam", "fields": [{"name": "a", "label": "A"}],
                                                            "notify_emails": "victim@example.org"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("access to this project", r.get_json()["error"])

    def test_form_submitted_event_reaches_outgoing_webhooks(self):
        self.app.config["WEBHOOK_ALLOW_PRIVATE"] = True
        r = self.post(f"/api/projects/{self.slug}/webhooks", {"url": "https://hooks.example.test/x", "events": ["form.submitted"]})
        self.assertEqual(r.status_code, 201, r.get_json())
        self.submit({"cv": ("cv.docx", b"PK..")})
        conn = connect(self.app.config["DATABASE"])
        row = conn.execute("SELECT event, payload_json FROM outgoing_deliveries").fetchone()
        conn.close()
        self.assertEqual(row["event"], "form.submitted")
        body = json.loads(row["payload_json"])["data"]
        self.assertEqual(body["submission"]["files"][0]["filename"], "cv.docx")
        self.assertEqual(body["submission"]["data"]["name"], "Ana")

    def test_deleting_a_submission_or_project_removes_files(self):
        self.submit({"cv": ("cv.pdf", b"%PDF 1")})
        base = f"/api/projects/{self.slug}/forms/{self.form['id']}/submissions"
        sid = self.client.get(base).get_json()["submissions"][0]["id"]
        folder = Path(self.app.config["INSTANCE_DIR"]) / "form-files"
        self.assertEqual(len([p for p in folder.rglob("*") if p.is_file()]), 1)
        self.assertEqual(self.client.delete(f"{base}/{sid}", headers={"X-CSRF-Token": self.csrf()}).status_code, 200)
        self.assertEqual(len([p for p in folder.rglob("*") if p.is_file()]), 0)
        self.submit({"cv": ("cv.pdf", b"%PDF 2")})
        r = self.client.delete(f"/api/projects/{self.slug}", json={"confirm": self.slug}, headers={"X-CSRF-Token": self.csrf()})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(len([p for p in folder.rglob("*") if p.is_file()]), 0)
