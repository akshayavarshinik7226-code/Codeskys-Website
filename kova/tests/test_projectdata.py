"""Data & storage and Reviews (kova.projectdata): real files of the deployed archive, dataset validation, storage
history, integrity verification and evidence-based reviews, with the project's access rules."""
import io
import json

from kova.db import connect
from kova.users import create_user
from .base import AppTestCase, STUDENT
from .test_uploads import make_zip

SITE = {"index.html": "<h1>Fleet</h1>", "data/fleet.csv": "id,name,region\n1,a,eu\n2,b,us\n",
        "data/ragged.csv": "a,b\n1\n2,3\n", "data/meta.json": json.dumps([{"k": 1}, {"k": 2}]),
        "data/broken.json": "{not json", "notes/README.md": "# Notes", "js/app.js": "fetch('data/fleet.csv')"}


class ProjectDataCase(AppTestCase):
    def setUp(self):
        super().setUp()
        self.login(STUDENT[0], STUDENT[2])

    def send(self, path, form):
        return self.client.post(path, data=form, content_type="multipart/form-data",
                                headers={"X-CSRF-Token": self.csrf()})

    def deploy(self, files, name="Fleet"):
        r = self.send("/api/projects/upload", {"name": name, "file": (io.BytesIO(make_zip(files).getvalue()), "s.zip")})
        self.assertEqual(r.status_code, 201, r.get_json())
        from kova import jobs
        jobs.drain(self.app.config["DATABASE"], self.app.config)
        return r.get_json()["project"]["slug"]

    def other_client(self, role=None, slug=None):
        conn = connect(self.app.config["DATABASE"])
        uid = create_user(conn, "o2@example.test", "Other", "other-pass-123456", role="student")
        if role:
            pid = conn.execute("SELECT id FROM projects WHERE slug = ?", (slug,)).fetchone()[0]
            conn.execute("INSERT INTO project_members (project_id, user_id, role, added_by, added_at) "
                         "VALUES (?,?,?,?,datetime('now'))", (pid, uid, role, self.student_id))
            conn.commit()
        conn.close()
        other = self.app.test_client()
        self.login("o2@example.test", "other-pass-123456", client=other)
        return other


class StorageTests(ProjectDataCase):
    def test_files_are_the_real_archive_members(self):
        slug = self.deploy(SITE)
        r = self.client.get(f"/api/projects/{slug}/storage/files").get_json()
        self.assertTrue(r["available"], r)
        paths = {f["path"]: f for f in r["files"]}
        self.assertEqual(set(paths), set(SITE))
        self.assertEqual(paths["data/fleet.csv"]["bytes"], len(SITE["data/fleet.csv"]))
        self.assertEqual(paths["data/fleet.csv"]["kind"], "data")
        self.assertRegex(paths["index.html"]["crc32"], r"^[0-9a-f]{8}$")

    def test_overview_reports_stored_bytes_and_history(self):
        slug = self.deploy(SITE)
        o = self.client.get(f"/api/projects/{slug}/storage/overview").get_json()
        self.assertEqual(o["project"]["archives"], 1)
        self.assertGreater(o["project"]["archive_bytes"], 0)
        self.assertEqual(o["source"]["files"], len(SITE))
        self.assertEqual(o["source"]["directories"], 3)
        self.assertEqual(len(o["history"]), 1)
        self.assertEqual(o["history"][0]["cumulative_bytes"], o["project"]["archive_bytes"])

    def test_datasets_are_validated_from_their_content(self):
        slug = self.deploy(SITE)
        d = {x["path"]: x for x in self.client.get(f"/api/projects/{slug}/storage/datasets").get_json()["datasets"]}
        self.assertEqual((d["data/fleet.csv"]["rows"], d["data/fleet.csv"]["columns"]), (2, 3))
        self.assertEqual(d["data/fleet.csv"]["validation"], "valid")
        self.assertEqual(d["data/fleet.csv"]["integrity"], "ok")
        self.assertEqual(d["data/fleet.csv"]["used_by"], ["js/app.js"])
        self.assertEqual(d["data/ragged.csv"]["validation"], "warning")
        self.assertEqual(d["data/broken.json"]["validation"], "invalid")
        self.assertEqual(d["data/meta.json"]["rows"], 2)

    def test_dataset_versions_follow_the_deployments(self):
        slug = self.deploy(SITE)
        r = self.send(f"/api/projects/{slug}/upload",
                      {"file": (io.BytesIO(make_zip(SITE | {"data/fleet.csv": "id\n9\n"}).getvalue()), "s.zip")})
        self.assertEqual(r.status_code, 201, r.get_json())
        from kova import jobs
        jobs.drain(self.app.config["DATABASE"], self.app.config)
        d = {x["path"]: x for x in self.client.get(f"/api/projects/{slug}/storage/datasets").get_json()["datasets"]}
        self.assertEqual(d["data/fleet.csv"]["version"], 2)
        self.assertEqual(d["data/meta.json"]["version"], 1)

    def test_verify_matches_the_uploaded_digest(self):
        slug = self.deploy(SITE)
        v = self.post(f"/api/projects/{slug}/storage/files/verify").get_json()
        self.assertTrue(v["ok"], v)
        self.assertTrue(v["matches_upload"])
        self.assertIsNone(v["first_bad_member"])

    def test_download_is_an_attachment_and_never_rendered(self):
        slug = self.deploy(SITE)
        r = self.client.get(f"/api/projects/{slug}/storage/files/raw?path=index.html")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data, b"<h1>Fleet</h1>")
        self.assertIn("attachment", r.headers["Content-Disposition"])
        self.assertEqual(r.mimetype, "application/octet-stream")
        self.assertEqual(self.client.get(f"/api/projects/{slug}/storage/files/raw?path=../x").status_code, 404)
        self.assertEqual(self.client.get(f"/api/projects/{slug}/storage/files/raw?path=nope").status_code, 404)

    def test_other_accounts_see_nothing(self):
        slug = self.deploy(SITE)
        other = self.other_client()
        for path in ("storage/overview", "storage/files", "storage/datasets", "storage/files/raw?path=index.html",
                     "reviews"):
            self.assertEqual(other.get(f"/api/projects/{slug}/{path}").status_code, 404, path)

    def test_a_viewer_reads_but_cannot_download_or_run_reviews(self):
        slug = self.deploy(SITE)
        viewer = self.other_client("viewer", slug)
        self.assertEqual(viewer.get(f"/api/projects/{slug}/storage/files").status_code, 200)
        self.assertFalse(viewer.get(f"/api/projects/{slug}/storage/files").get_json()["can_download"])
        self.assertEqual(viewer.get(f"/api/projects/{slug}/storage/files/raw?path=index.html").status_code, 404)
        r = viewer.post(f"/api/projects/{slug}/reviews", headers={"X-CSRF-Token": self.csrf(viewer)})
        self.assertEqual(r.status_code, 404)


class ReviewTests(ProjectDataCase):
    def test_findings_come_from_evidence(self):
        slug = self.deploy(SITE | {"certs/server.key": "DB_PASSWORD=hunter2\n",
                                   "notes/key.txt": "-----BEGIN RSA PRIVATE KEY-----\nabc\n"})
        r = self.post(f"/api/projects/{slug}/reviews")
        self.assertEqual(r.status_code, 201, r.get_json())
        rev = r.get_json()["review"]
        by = {f["code"]: f for f in rev["findings"]}
        self.assertEqual(by["security.secret_files"]["severity"], "critical")    # served as a static site
        self.assertIn("certs/server.key", by["security.secret_files"]["evidence"])
        self.assertIn("notes/key.txt: private key", by["security.secret_values"]["evidence"])
        self.assertNotIn("hunter2", json.dumps(rev))                             # values are never copied
        self.assertIn("data/ragged.csv: 1 row do not have 2 columns like the header",
                      by["datasets.validation"]["evidence"])
        self.assertEqual(rev["counts"]["critical"], 1)
        self.assertTrue(any(x.startswith("File integrity") for x in rev["passed"]))

    def test_plain_credentials_in_environment_variables(self):
        slug = self.deploy({"index.html": "x"})
        self.post(f"/api/projects/{slug}/env", {"key": "STRIPE_API_KEY", "value": "x", "is_secret": False})
        rev = self.post(f"/api/projects/{slug}/reviews").get_json()["review"]
        f = next(f for f in rev["findings"] if f["code"] == "config.plain_secrets")
        self.assertEqual((f["severity"], f["evidence"]), ("high", ["STRIPE_API_KEY"]))

    def test_a_clean_project_has_no_invented_findings(self):
        slug = self.deploy({"index.html": "<h1>ok</h1>"})
        rev = self.post(f"/api/projects/{slug}/reviews").get_json()["review"]
        self.assertEqual([f for f in rev["findings"] if f["severity"] != "info"], [])

    def test_comparison_shows_resolved_and_new_findings(self):
        slug = self.deploy(SITE | {"certs/server.key": "X=1"})
        first = self.post(f"/api/projects/{slug}/reviews").get_json()["review"]
        r = self.send(f"/api/projects/{slug}/upload", {"file": (io.BytesIO(make_zip(SITE).getvalue()), "s.zip")})
        self.assertEqual(r.status_code, 201)
        from kova import jobs
        jobs.drain(self.app.config["DATABASE"], self.app.config)
        second = self.post(f"/api/projects/{slug}/reviews").get_json()["review"]
        got = self.client.get(f"/api/projects/{slug}/reviews/{second['id']}").get_json()["review"]
        self.assertEqual(got["comparison"]["against"], first["id"])
        self.assertIn("security.secret_files", [f["code"] for f in got["comparison"]["resolved"]])
        listed = self.client.get(f"/api/projects/{slug}/reviews").get_json()["reviews"]
        self.assertEqual([x["id"] for x in listed], [second["id"], first["id"]])
