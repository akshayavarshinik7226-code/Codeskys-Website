"""The codeskys CLI against a real HTTP server running this app (not mocked)."""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

from werkzeug.serving import make_server

from kova import jobs

from .test_platform import PlatformCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cli"))
import codeskys  # noqa: E402


class CliEndToEnd(PlatformCase):
    def setUp(self):
        super().setUp()
        self.server = make_server("127.0.0.1", 0, self.app, threaded=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.stop = threading.Event()

        def worker():
            while not self.stop.is_set():
                jobs.drain(self.app.config["DATABASE"], self.app.config, limit=20)
                time.sleep(0.1)
        threading.Thread(target=worker, daemon=True).start()
        self.home = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.home)
        self.old_config = (codeskys.CONFIG_DIR, codeskys.CONFIG)
        codeskys.CONFIG_DIR = os.path.join(self.home, ".codeskys")
        codeskys.CONFIG = os.path.join(codeskys.CONFIG_DIR, "config.json")

    def tearDown(self):
        self.stop.set()
        self.server.shutdown()
        os.chdir(self.cwd)
        codeskys.CONFIG_DIR, codeskys.CONFIG = self.old_config
        super().tearDown()

    def cli(self, *argv):
        out, errs = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(errs):
            try:
                code = codeskys.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue() + errs.getvalue()

    def token(self, scope="full"):
        self.as_student()
        return self.call("post", "/api/tokens", {"name": "cli", "scope": scope}).get_json()["token"]

    def test_full_upload_workflow(self):
        token = self.token()
        code, out = self.cli("login", "--url", self.url, "--token", token)
        self.assertEqual(code, 0, out)
        if os.name == "posix":      # Windows has no mode bits; the file lives in the user's own profile
            self.assertEqual(os.stat(codeskys.CONFIG).st_mode & 0o777, 0o600)
        self.assertIn("sam@example.test", self.cli("whoami")[1])
        # Create an upload project through the API, link it, deploy this folder.
        site = Path(self.home, "site")
        site.mkdir()
        (site / "index.html").write_text("<h1>from cli</h1>")
        (site / ".env").write_text("SECRET=never-uploaded")
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("index.html", "first")
        tok = self.csrf()
        r = self.client.post("/api/projects/upload", data={"file": (io.BytesIO(buf.getvalue()), "s.zip"), "name": "cli-site"},
                             headers={"X-CSRF-Token": tok}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 201)
        self.wait(r.get_json()["deployment_id"])                  # live uploads.create_from_upload
        self.assertEqual(self.cli("init", "cli-site")[0], 0)
        self.assertEqual(json.loads(Path("codeskys.json").read_text())["project"], "cli-site")
        code, out = self.cli("deploy", "--dir", str(site), "--wait")
        self.assertEqual(code, 0, out)
        self.assertIn("ready", out)
        # Live uploaded sites are served at /live/<slug>/ (or <slug>.<KOVA_SITES_DOMAIN>).
        self.assertEqual(self.client.get("/live/cli-site/").data, b"<h1>from cli</h1>")
        self.assertEqual(self.client.get("/live/cli-site/.env").status_code, 404)
        code, out = self.cli("projects")
        self.assertIn("cli-site", out)
        self.assertIn("ready", self.cli("status")[1])
        self.assertIn("Live at", self.cli("logs")[1])
        # Older deployments are kept as history and are never republished (live product rule):
        # the CLI reports the refusal clearly instead of pretending to roll back.
        code, out = self.cli("rollback")
        self.assertEqual(code, 1, out)
        self.assertIn("latest deployment", out)
        self.assertEqual(self.client.get("/live/cli-site/").data, b"<h1>from cli</h1>")
        self.assertEqual(self.cli("env", "set", "API_KEY=abc123xyz", "MODE=dev", "--plain")[0], 0)
        out = self.cli("env", "list")[1]
        self.assertIn("MODE", out)
        self.assertEqual(self.cli("env", "rm", "MODE")[0], 0)
        code, out = self.cli("delete", "--yes")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.cli("logout")[0], 0)
        self.assertEqual(self.cli("projects")[0], 1)                        # logged out

    def test_git_project_deploy_and_errors(self):
        token = self.token()
        self.cli("login", "--url", self.url, "--token", token)
        self.create(deploy=False)
        code, out = self.cli("deploy", "-p", "web-app", "--wait")
        self.assertEqual(code, 0, out)
        self.assertIn("(simulated)", out)                                  # never presented as real
        code, out = self.cli("status", "-p", "nope")
        self.assertEqual(code, 1)
        self.assertIn("not found", out.lower())
        self.assertEqual(self.cli("login", "--url", self.url, "--token", "bad")[0], 1)

    def test_scoped_tokens(self):
        read = self.token("read")
        deploy = self.token("deploy")
        self.create(deploy=False)
        self.cli("login", "--url", self.url, "--token", read)
        self.assertEqual(self.cli("projects")[0], 0)
        code, out = self.cli("deploy", "-p", "web-app")
        self.assertEqual(code, 1)
        self.assertIn("'read' scope", out)
        self.cli("login", "--url", self.url, "--token", deploy)
        self.assertEqual(self.cli("deploy", "-p", "web-app")[0], 0)
        code, out = self.cli("env", "set", "-p", "web-app", "X=1")
        self.assertEqual(code, 1)
        self.assertIn("'deploy' scope", out)
        code, out = self.cli("delete", "-p", "web-app", "--yes")
        self.assertEqual(code, 1)


class ApiDocsAndVersioning(PlatformCase):
    def test_openapi_lists_routes_and_v1_prefix_works(self):
        spec = self.client.get("/api/openapi.json").get_json()
        self.assertEqual(spec["openapi"], "3.1.0")
        self.assertIn("/api/v1/projects/{slug}/deploy", spec["paths"])
        self.assertIn("post", spec["paths"]["/api/v1/projects/{slug}/deploy"])
        self.assertIn("/api/v1/deployments/{dep_id}/diagnosis", spec["paths"])
        self.as_student()
        r = self.client.get("/api/v1/projects")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["X-Codeskys-API-Version"], "1")
        self.assertEqual(self.client.get("/api/v1/nope").get_json(), {"error": "Not found."})
