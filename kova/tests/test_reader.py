"""Program projects: recognised in New project, read from the live website and the repository, never filled in from the original."""
import io
import json
import tarfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from .base import ADMIN, STUDENT, AppTestCase
from kova import reader
from kova.db import connect

PROFILE = reader.PROFILES["cognix"]
STUB = b'def answer(q):\n    """Doc."""\n    raise NotImplementedError("implement me")\n'
DONE = b'def answer(q):\n    return q.upper()\n'


class LiveProject(BaseHTTPRequestHandler):
    pages = {}

    def do_GET(self):
        hit = self.pages.get(self.path) or self.pages.get(self.path.split("?")[0])
        status, ctype, body = hit if hit else (200, "text/html", self.pages["/"][2]) if "." in self.path else (404, "application/json", b"{}")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def js(data):
    return 200, "application/json", json.dumps(data).encode()


class ReaderTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.app.config.update(READER_ALLOW_PRIVATE=True)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), LiveProject)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.live = f"http://127.0.0.1:{self.server.server_port}"
        LiveProject.pages = {
            "/": (200, "text/html", b'<!doctype html><html><head><title>x</title><script type="module" crossorigin src="/assets/app-1.js"></script></head><body></body></html>'),
            "/assets/app-1.js": (200, "application/javascript", b'const logo="/logo.svg";const gone="/missing.png";fetch("/api/runs")'),
            "/logo.svg": (200, "image/svg+xml", b"<svg xmlns='http://www.w3.org/2000/svg'/>"),
            "/.well-known/project-verify": js({"project_id": "cognix"}),
            "/.well-known/project-results": js({"status": "ready", "answered_at": "2026-12-24T01:00:00+00:00", "answers": [
                {"question": "Which branch is lowest?", "status": "answered", "answer": "Pune </script><script>alert(1)</script>", "key_numbers": [{"label": "OTD", "value": 81.5}]},
                {"question": "What is the policy?", "status": "not_built"}]}),
            "/api/runs": js([{"run_id": "RUN-1", "status": "completed"}, {"run_id": "../../x", "status": "completed"}]),
            "/api/runs/RUN-1": js({"run_id": "RUN-1", "status": "completed", "goal": "Reduce delays in Pune", "report": "Three lanes need a second vehicle."}),
        }
        self.repo = {"backend/app/verify/routes.py": b"x", "backend/app/agents/critic.py": DONE, "backend/app/tools/penalty_calculator.py": DONE,
                     "backend/app/tools/dispatch_desk.py": STUB, "frontend/src/pages/Dashboard.jsx": b"export default 1"}
        self.meta = {"default_branch": "main", "permissions": {"push": True}}
        p = mock.patch.object(reader, "_github", side_effect=self.github)
        p.start(); self.addCleanup(p.stop)
        self.licensed = [{"url": self.live, "license_id": "LIC-1", "status": "active", "project": "COGNIX"}]
        p = mock.patch.object(reader, "licensed_projects", side_effect=lambda user: self.licensed)
        p.start(); self.addCleanup(p.stop)
        self.login(STUDENT[0], STUDENT[2])
        p = mock.patch.object(reader, "github_token", side_effect=lambda db, user: "token" if user["role"] != "admin" else None)
        p.start(); self.addCleanup(p.stop)

    def github(self, path, token, **kw):
        r = mock.Mock(status_code=200)
        if "/tarball/" in path:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                for name, raw in self.repo.items():
                    info = tarfile.TarInfo("sam-cognix-abc/05_Starter_Code/" + name); info.size = len(raw)
                    tar.addfile(info, io.BytesIO(raw))
            r.iter_content = lambda n: [buf.getvalue()]
        elif "/git/trees/" in path:
            r.json = lambda: {"tree": [{"path": "05_Starter_Code/" + n} for n in self.repo]}
        else:
            r.json = lambda: self.meta
            if self.meta is None:
                r.status_code = 404
        return r

    def create(self, **more):
        return self.post("/api/project-reader/create", {"live_url": self.live, "github_url": "https://github.com/sam/cognix-sam", **more})

    def published(self):
        paths = list((reader.Path(self.app.config["UPLOAD_DIR"]) if "UPLOAD_DIR" in self.app.config else reader.Path(self.tmp)).rglob("*.zip")) or list(reader.Path(self.tmp).rglob("*.zip"))
        z = zipfile.ZipFile(paths[0])
        return {n: z.read(n) for n in z.namelist()}

    def test_live_address_and_repository_are_recognised(self):
        d = self.post("/api/project-reader/inspect", {"url": self.live}).get_json()
        self.assertTrue(d["known"]); self.assertEqual(d["project"]["name"], "COGNIX"); self.assertTrue(d["github_connected"])
        self.assertTrue(self.post("/api/project-reader/inspect", {"url": "https://github.com/sam/cognix-sam"}).get_json()["known"])

    def test_new_project_knows_whether_the_license_is_missing(self):
        self.assertIs(self.post("/api/project-reader/inspect", {"url": self.live}).get_json()["licensed"], True)
        self.licensed = []
        self.assertIs(self.post("/api/project-reader/inspect", {"url": self.live}).get_json()["licensed"], False)
        self.assertIsNone(self.post("/api/project-reader/inspect", {"url": "https://github.com/sam/cognix-sam"}).get_json()["licensed"])

    def test_other_projects_continue_with_the_normal_deployment(self):
        self.repo = {"package.json": b"{}"}
        self.assertEqual(self.post("/api/project-reader/inspect", {"url": "https://github.com/sam/shop"}).get_json(), {"known": False, "repository": True})
        self.assertEqual(self.post("/api/project-reader/inspect", {"url": "https://gitlab.com/sam/shop"}).get_json(), {"known": False, "repository": True})
        LiveProject.pages["/.well-known/project-verify"] = (404, "application/json", b"{}")
        self.assertEqual(self.post("/api/project-reader/inspect", {"url": self.live}).get_json(), {"known": False, "repository": False})

    def test_project_page_shows_only_the_candidates_own_work(self):
        r = self.create()
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertTrue(r.get_json()["project"]["program"])
        files = self.published()
        page = files["index.html"].decode()
        self.assertIn("Self-evaluation", page); self.assertIn("Completed", page)
        self.assertIn("Business tools", page); self.assertIn("In progress", page)
        self.assertNotIn("Long-term memory", page)
        self.assertIn("Dashboard", page); self.assertIn("Reduce delays in Pune", page); self.assertIn("LIC-1", page)
        self.assertIn("1 of 2 business questions could not be answered", page)
        self.assertNotIn("<script", page)
        self.assertNotRegex(page.lower(), r"stored|kit|original|backend|codeskys")

    def test_front_end_is_published_with_its_saved_data(self):
        slug = self.create().get_json()["project"]["slug"]
        files = self.published()
        self.assertEqual({"app/index.html", "app/assets/app-1.js", "app/logo.svg", "app/_view/data.js", "app/_view/view.js", "index.html"}, set(files))
        self.assertIn(f'src="/live/{slug}/app/assets/app-1.js"', files["app/index.html"].decode())
        self.assertIn(f'"/live/{slug}/app/logo.svg"', files["app/assets/app-1.js"].decode())
        self.assertNotIn(b"</script>", files["app/_view/data.js"])
        self.assertIn(b"/api/runs/RUN-1", files["app/_view/data.js"])

    def test_unchanged_kit_shows_no_work(self):
        with self.app.app_context():
            kit = {f"05_Starter_Code/{n}": b"x" for n in PROFILE["kit"]}
            with mock.patch.object(reader, "fingerprint", side_effect=lambda raw: "same"), mock.patch.dict(PROFILE, {"kit": {n: "same" for n in PROFILE["kit"]}}):
                work = reader.compare(PROFILE, kit)
        self.assertEqual({c["state"] for c in work["capabilities"]}, {"none"})
        self.assertEqual((work["files"], work["screens"], work["tests"]), (0, [], 0))

    def test_what_counts_as_written(self):
        for source, expected in ((DONE, (1, 0)), (STUB, (0, 1)), (DONE + STUB.replace(b"answer", b"other"), (1, 1)), (b"class Base:\n    'Implement me.'\n", (0, 1)),
                                 (b"class State(dict):\n    goal: str\n", (1, 0)), (b"def broken(:\n", (0, 0)), (b"def a():\n    pass\n", (0, 1)), (b"# only a comment\n", (0, 1))):
            self.assertEqual(reader._functions(source), expected, source)

    def test_only_the_owner_can_create_it(self):
        self.licensed = []
        r = self.create(); self.assertEqual((r.status_code, r.get_json()["code"]), (403, "license"))
        self.licensed = [{"url": "https://somebody-else.example.com"}]
        self.assertEqual(self.create().status_code, 403)
        self.licensed = [{"url": self.live}]
        self.meta = {"default_branch": "main", "permissions": {"push": False}}
        r = self.create(); self.assertEqual((r.status_code, r.get_json()["code"]), (403, "github"))
        self.meta = None
        r = self.create(); self.assertEqual((r.status_code, r.get_json()["code"]), (409, "github"))
        self.app.config["GITHUB_APP_SLUG"] = "codeskys-reader"
        r = self.create(); self.assertEqual((r.status_code, r.get_json()["code"]), (409, "github_access"))
        conn = connect(self.app.config["DATABASE"])
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 0); conn.close()

    def test_the_owner_is_recognised_with_a_read_only_token(self):
        from kova.providers import store_account
        self.meta = {"default_branch": "main", "permissions": {"push": False}, "owner": {"login": "Sam"}}
        self.assertEqual(self.create().status_code, 403)                       # no connected account
        with self.app.app_context():
            conn = connect(self.app.config["DATABASE"])
            store_account(conn, self.student_id, "github", {"id": 7, "username": "sam", "name": "Sam"}, "token"); conn.close()
        self.assertEqual(self.create().status_code, 201)

    def test_a_connected_github_account_is_needed(self):
        with mock.patch.object(reader, "github_token", return_value=None):
            r = self.create()
        self.assertEqual(r.status_code, 409); self.assertIn("Connect your GitHub account first", r.get_json()["error"])

    def test_both_links_are_needed_and_kept(self):
        self.assertEqual(self.create(github_url="").status_code, 422)
        self.assertEqual(self.create().status_code, 201)
        d = self.post("/api/project-reader/inspect", {"url": self.live}).get_json()
        self.assertEqual(d["github_url"], "https://github.com/sam/cognix-sam")

    def test_refresh_reads_again_and_strangers_cannot(self):
        slug = self.create().get_json()["project"]["slug"]
        other = self.app.test_client()
        self.assertIn(self.post(f"/api/project-reader/{slug}/refresh", client=other).status_code, (401, 403))
        self.repo["backend/app/tools/dispatch_desk.py"] = DONE
        r = self.post(f"/api/project-reader/{slug}/refresh")
        self.assertEqual(r.status_code, 200, r.get_json()); self.assertEqual(r.get_json()["summary"]["completed"], 2)

    def test_private_addresses_are_refused(self):
        self.app.config["READER_ALLOW_PRIVATE"] = False
        for url in ("https://127.0.0.1", "https://localhost", "http://example.com", "https://user:pw@example.com", "ftp://example.com"):
            r = self.post("/api/project-reader/inspect", {"url": url})
            self.assertEqual(r.status_code, 422, url)

    def test_repository_code_is_never_run(self):
        self.repo["backend/app/agents/critic.py"] = b"import os\nos.environ['READER_RAN'] = '1'\ndef a():\n    return 1\n"
        self.assertEqual(self.create().status_code, 201)
        self.assertNotIn("READER_RAN", reader.__import__("os").environ if hasattr(reader, "__import__") else __import__("os").environ)

    def test_admin_can_test_without_a_license(self):
        self.licensed = []
        self.meta = {"default_branch": "main"}
        c = self.app.test_client(); self.login(ADMIN[0], ADMIN[2], client=c)
        r = self.post("/api/project-reader/create", {"live_url": self.live, "github_url": "https://github.com/sam/cognix-sam"}, client=c)
        self.assertEqual(r.status_code, 201, r.get_json())
