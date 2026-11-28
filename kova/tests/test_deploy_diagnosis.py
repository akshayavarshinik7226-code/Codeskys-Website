"""Production 2026-11-18, deployment 77 (cortex.demo): "Dockerfile detected in cortexhr-main/phase-1/,
build finished, health check failed", with no reason given.

The repository holds three copies of a project (phase-1/, phase-2/, phase-3/). Codeskys took the first
folder; its Dockerfile runs a batch job (``python -m cortexhr_features.build``) that ends, declares no
port, and Codeskys waited on port 3000. phase-2/ and phase-3/ define a FastAPI app (``app/main.py``,
``app = create_app()``) whose Dockerfiles also run the batch job. Coolify reported the app container
as "exited"; the app's own output needs a token ability Codeskys does not have (403).
"""
import base64
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from kova import buildpolicy, composegen, projectscan

from .test_coolify import FakeCoolify, compose_sent
from .test_coolify_readiness import PATCH, ReadinessCase

BATCH_DOCKERFILE = ('FROM python:3.12-slim\nWORKDIR /app\nCOPY requirements.txt .\nRUN pip install -r requirements.txt\n'
                    'COPY src ./src\n# Default: build the feature pipeline.\nCMD ["python", "-m", "cortexhr_features.build"]\n')
FACTORY_APP = ('from fastapi import FastAPI\n\n\ndef create_app():\n    app = FastAPI(title="CortexHR")\n\n'
               '    @app.get("/health")\n    def health():\n        return {"status": "ok"}\n    return app\n\n\n'
               'app = create_app()\n')
PIPELINE_REQS = "pandas\nscikit-learn\njoblib\n"
API_REQS = "fastapi\nuvicorn\npandas\nscikit-learn\n"
# phase-3 is the finished version: it adds the explainability libraries.
LATEST_REQS = API_REQS + "shap\nlightgbm\n"


def cortex_repo() -> dict:
    """The shape of akshayavarshinik7226-code/cortex.demo at 79afe55 (contents shortened)."""
    repo = {"README.md": "# CortexHR", "cortexhr-main/README.md": "# CortexHR AI/ML"}
    for phase, reqs, api in (("phase-1", PIPELINE_REQS, False), ("phase-2", API_REQS, True),
                             ("phase-3", LATEST_REQS, True)):
        base = f"cortexhr-main/{phase}/"
        repo.update({base + "Dockerfile": BATCH_DOCKERFILE, base + "requirements.txt": reqs,
                     base + "cortexhr_features/build.py": "from src.features.cli import main\nmain()\n",
                     base + "src/__init__.py": "", base + "README.md": f"# {phase}"})
        if api:
            repo.update({base + "app/__init__.py": "", base + "app/main.py": FACTORY_APP})
    return repo


class FolderChoiceTests(unittest.TestCase):
    """projectscan: which folder, and which preset, an app in a folder is built from."""

    def scan(self, repo):
        return projectscan.detect(set(repo), repo.get)

    def test_the_folder_with_a_web_app_wins_over_one_whose_dockerfile_runs_a_batch_job(self):
        self.assertEqual(self.scan(cortex_repo()), ("fastapi", "cortexhr-main/phase-3"))

    def test_the_latest_phase_is_deployed(self):
        # CortexHR: phase-2/ and phase-3/ both hold app/main.py; phase-3/ is the finished app.
        self.assertEqual(self.scan(cortex_repo()), ("fastapi", "cortexhr-main/phase-3"))
        without_3 = {k: v for k, v in cortex_repo().items() if "phase-3/" not in k}
        self.assertEqual(self.scan(without_3), ("fastapi", "cortexhr-main/phase-2"))
        no_web_in_3 = {k: v for k, v in cortex_repo().items() if "phase-3/app/" not in k}
        self.assertEqual(self.scan(no_web_in_3), ("fastapi", "cortexhr-main/phase-2"),
                         "a later phase without a web app does not hide an earlier one that has it")
        top = {k.removeprefix("cortexhr-main/"): v for k, v in cortex_repo().items() if k.startswith("cortexhr-main/")}
        self.assertEqual(self.scan(top), ("fastapi", "phase-3"))

    def test_numbered_folders_put_the_latest_first_and_leave_others_in_place(self):
        self.assertEqual(projectscan.latest_first(["api", "part1", "part2", "web", "part10"]),
                         ["api", "part10", "part2", "web", "part1"])
        self.assertEqual(projectscan.latest_first(["x/v1", "x/v2", "y/v3"]), ["x/v2", "x/v1", "y/v3"])
        self.assertEqual(projectscan.latest_first(["week-1", "phase-2"]), ["week-1", "phase-2"])

    def test_a_dockerfile_that_declares_a_port_is_kept(self):
        repo = cortex_repo()
        repo["cortexhr-main/phase-3/Dockerfile"] = BATCH_DOCKERFILE.replace("CMD", "EXPOSE 8080\nCMD")
        self.assertEqual(self.scan(repo), ("docker", "cortexhr-main/phase-3"))

    def test_a_dockerfile_that_starts_the_web_app_is_kept(self):
        repo = cortex_repo()
        for phase in ("phase-1", "phase-2", "phase-3"):
            repo[f"cortexhr-main/{phase}/Dockerfile"] = BATCH_DOCKERFILE.replace(
                '["python", "-m", "cortexhr_features.build"]', '["uvicorn", "app.main:app", "--host", "0.0.0.0"]')
        self.assertEqual(self.scan(repo), ("docker", "cortexhr-main/phase-3"))

    def test_only_a_batch_job_still_gives_its_folder(self):
        repo = {k: v for k, v in cortex_repo().items() if "phase-1/" in k or "/" not in k}
        self.assertEqual(self.scan(repo), ("docker", "cortexhr-main/phase-1"),
                         "the deployment then explains the missing web server instead of 'no Dockerfile'")

    def test_an_app_at_the_top_level_is_never_moved_into_a_folder(self):
        repo = {"Dockerfile": BATCH_DOCKERFILE, **cortex_repo()}
        self.assertEqual(self.scan(repo), ("docker", ""))

    def test_the_start_command_finds_an_app_made_by_a_factory_in_a_package(self):
        files = {"app/__init__.py", "app/main.py", "requirements.txt"}
        read = {"app/main.py": FACTORY_APP, "requirements.txt": API_REQS}.get
        self.assertEqual(projectscan.entry_start("fastapi", files, read),
                         "uvicorn app.main:app --host 0.0.0.0 --port 8000")
        # A top-level app still comes first, and the preset's own file keeps the preset's command.
        files |= {"main.py"}
        read = {"app/main.py": FACTORY_APP, "main.py": "from fastapi import FastAPI\napp = FastAPI()\n"}.get
        self.assertIsNone(projectscan.entry_start("fastapi", files, read))

    def test_a_zip_upload_with_phase_folders_picks_the_web_app_too(self):
        from kova import uploads
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cortex.zip"
            with zipfile.ZipFile(path, "w") as zf:
                for name, text in cortex_repo().items():
                    zf.writestr("cortex/" + name, text)
            found = uploads.source_plan(path)
        self.assertEqual((found["framework"], found["root_dir"]), ("fastapi", "cortexhr-main/phase-3"))

    def test_an_uploaded_cortexhr_folder_deploys_phase_3(self):
        # The student zips cortexhr-main/ itself: phase-1/ phase-2/ phase-3/ are at the top of the upload.
        from kova import uploads
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cortexhr-main.zip"
            with zipfile.ZipFile(path, "w") as zf:
                for name, text in cortex_repo().items():
                    if name.startswith("cortexhr-main/"):
                        zf.writestr(name, text)
            found = uploads.source_plan(path)
        self.assertEqual((found["framework"], found["root"], found["root_dir"]),
                         ("fastapi", "cortexhr-main", "phase-3"))


class StartInstructionTests(unittest.TestCase):
    def test_forms(self):
        cases = [
            ('FROM a\nCMD ["python", "-m", "x.build"]\n', "python -m x.build"),
            ("FROM a\nCMD python app.py\n", "python app.py"),
            ('FROM a\nENTRYPOINT ["python"]\nCMD ["serve.py"]\n', "python serve.py"),
            ('FROM a AS build\nCMD ["make"]\nFROM b\nCMD ["nginx", "-g", "daemon off;"]\n', "nginx -g daemon off;"),
            ("FROM a\nCMD gunicorn \\\n  app:app\n", "gunicorn    app:app"),
            ("FROM a\nRUN true\n", ""),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(buildpolicy.start_instruction(text), want)


class DockerfileStartCommandTests(unittest.TestCase):
    """The Start command in Project → Settings applies to a project built from its own Dockerfile."""

    def doc(self, start):
        project = {"framework": "docker", "repo_url": "https://github.com/acme/app", "root_dir": "",
                   "port": 8000, "slug": "app", "limits_memory": "512M", "limits_cpus": "0.5", "start_command": start}
        return composegen.for_service(project, {"id": 7, "commit_sha": "a" * 40})

    def test_no_start_command_keeps_the_image_command_and_the_single_service_shape(self):
        app = self.doc("")["services"]["app"]
        self.assertNotIn("entrypoint", app)
        self.assertNotIn("command", app)

    def test_the_start_command_replaces_the_image_command_and_passes_the_checks(self):
        doc = self.doc("uvicorn app.main:app --host 0.0.0.0 --port $PORT")
        app = doc["services"]["app"]
        self.assertEqual(app["entrypoint"], ["/bin/sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port $$PORT"],
                         "$ is a literal dollar for Compose, so the shell in the container expands $PORT")
        composegen.assert_safe_service(json.loads(json.dumps(doc)))       # as the gateway re-checks it
        for key in ("cap_drop", "security_opt", "pids_limit", "mem_limit"):
            self.assertIn(key, app, "the platform hardening stays")

    def test_a_multi_line_start_command_is_refused(self):
        with self.assertRaises(composegen.ComposeError):
            self.doc("uvicorn app:app\nrm -rf /")


class CortexDeploymentTests(ReadinessCase):
    """Deployments of the cortex.demo shape against the mocked Coolify."""

    def setUp(self):
        super().setUp()
        self.repo = cortex_repo()
        self.app.config["GIT_LOOKUPS"] = True
        for target, fn in (("kova.buildpolicy.fetch_file", lambda repo, sha, path, **k: self.repo.get(path)),
                           ("kova.buildpolicy.repository_files", lambda *a, **k: set(self.repo))):
            patcher = mock.patch(target, side_effect=fn)
            patcher.start()
            self.addCleanup(patcher.stop)
        resolve = mock.patch("kova.engine.resolve_commit", return_value=("f" * 40, "Complete GitHub merge"))
        resolve.start()
        self.addCleanup(resolve.stop)

    def project(self):
        return self.app_conn().execute("SELECT * FROM projects").fetchone()

    def test_a_new_dockerfile_project_is_built_from_the_web_app_folder(self):
        fake = FakeCoolify()
        d = self.deploy(fake)
        self.assertEqual(d["status"], "ready", d.get("error"))
        p = self.project()
        self.assertEqual((p["framework"], p["root_dir"], p["port"]), ("fastapi", "cortexhr-main/phase-3", 8000))
        self.assertEqual(p["start_command"], "uvicorn app.main:app --host 0.0.0.0 --port 8000")
        build = compose_sent(fake)["services"]["app"]["build"]
        self.assertTrue(build["context"].endswith(":cortexhr-main/phase-3"))
        self.assertIn("uvicorn app.main:app", build["dockerfile_inline"])
        self.assertIn("requirements.txt", build["dockerfile_inline"], "phase-3's own dependencies are installed")
        self.assertEqual(self.repo, cortex_repo(), "the student repository is only read")

    def _saved_on_phase_1(self):
        # Project 57 as it is in production: Dockerfile preset, root directory phase-1.
        conn = self.app_conn()
        conn.execute("UPDATE projects SET framework = 'docker', root_dir = 'cortexhr-main/phase-1', port = 3000")
        conn.commit()

    def test_a_batch_job_dockerfile_fails_with_the_stage_and_the_reason(self):
        self.dockerfile = BATCH_DOCKERFILE
        fake = FakeCoolify()
        fake.container_status = "exited"
        fake.app_statuses = ["starting:unknown", "degraded:unhealthy"]
        with mock.patch(PATCH, side_effect=fake):
            slug = self.create().get_json()["project"]["slug"]
        self._saved_on_phase_1()
        with mock.patch(PATCH, side_effect=fake):
            d = self.wait(self.call("post", f"/api/projects/{slug}/deploy").get_json()["deployment"]["id"])
        self.assertEqual(d["status"], "failed")
        self.assertIn("Container startup: failed", d["error"])
        self.assertIn("stopped by itself", d["error"])
        self.assertIn("Check that the start command (python -m cortexhr_features.build) starts a web server rather than a script that finishes", d["error"])
        logs = "\n".join(self.logs(d["id"]))
        self.assertIn("Start command: python -m cortexhr_features.build (from the Dockerfile).", logs)
        self.assertIn("declares no port (no EXPOSE line), so visitors are sent to port 3000", logs)
        self.assertIn("Build: finished. Container startup: failed", logs)
        self.assertIn("Recommended action:", logs)
        self.assertNotIn("Application output", logs, "Coolify refused the logs: nothing is invented")
        self.assertIn(("POST", f"/services/svc-123/stop"), [(c["method"], c["path"]) for c in fake.calls],
                      "a failed app does not stay running")
        # A student reads the same reason (nothing in it is redacted).
        r = self.call("get", f"/api/deployments/{d['id']}")
        if r.status_code == 200:
            self.assertIn("Container startup: failed", json.dumps(r.get_json()))

    def test_an_app_that_never_ran_is_not_reported_as_built(self):
        # Production 2026-11-18, deployment 83 (digitalocean/sample-django): pip could not install
        # psycopg2-binary==2.9.3 on Python 3.12, so the build failed; Coolify only ever said "exited".
        self.dockerfile = BATCH_DOCKERFILE
        fake = FakeCoolify()
        fake.container_status = "exited"
        fake.app_statuses = ["starting:unknown", "exited"]
        with mock.patch(PATCH, side_effect=fake):
            slug = self.create().get_json()["project"]["slug"]
        self._saved_on_phase_1()
        with mock.patch(PATCH, side_effect=fake):
            d = self.wait(self.call("post", f"/api/projects/{slug}/deploy").get_json()["deployment"]["id"])
        self.assertEqual(d["status"], "failed")
        self.assertTrue(d["error"].startswith("The app did not become available"), d["error"])
        self.assertNotIn("The build finished", d["error"])
        self.assertIn("the deployment engine never reported the app container running", d["error"])
        self.assertIn("Check that every requirement installs", d["error"])
        self.assertIn("Build: not confirmed.", "\n".join(self.logs(d["id"])))

    def test_a_running_app_on_the_wrong_port_says_so(self):
        self.dockerfile = BATCH_DOCKERFILE.replace('["python", "-m", "cortexhr_features.build"]',
                                                   '["uvicorn", "app.main:app", "--port", "8000"]')
        self.probe = lambda url, base="": (False, "HTTP 502")
        fake = FakeCoolify()
        fake.container_status = "running:healthy"
        with mock.patch(PATCH, side_effect=fake):
            slug = self.create().get_json()["project"]["slug"]
        self._saved_on_phase_1()
        with mock.patch(PATCH, side_effect=fake):
            d = self.wait(self.call("post", f"/api/projects/{slug}/deploy").get_json()["deployment"]["id"])
        self.assertEqual(d["status"], "failed")
        self.assertIn("Container startup: running. Health check: failed (HTTP 502)", d["error"])
        self.assertIn("listens on port 3000 on all network interfaces", d["error"])
        self.assertNotIn("stopped by itself", d["error"])

    def test_a_stale_exited_container_status_is_not_reported_while_the_service_runs(self):
        self.dockerfile = BATCH_DOCKERFILE
        self.probe = lambda url, base="": (False, "no answer (ConnectTimeout)")
        fake = FakeCoolify()
        fake.container_status = "exited"            # Coolify had not refreshed it
        with mock.patch(PATCH, side_effect=fake):
            slug = self.create().get_json()["project"]["slug"]
        self._saved_on_phase_1()
        with mock.patch(PATCH, side_effect=fake):
            d = self.wait(self.call("post", f"/api/projects/{slug}/deploy").get_json()["deployment"]["id"])
        self.assertNotIn("stopped by itself", d["error"])
        self.assertIn("Health check: failed", d["error"])

    def test_the_students_start_command_runs_the_web_app_from_the_dockerfile_build(self):
        self.dockerfile = BATCH_DOCKERFILE
        fake = FakeCoolify()
        with mock.patch(PATCH, side_effect=fake):
            slug = self.create().get_json()["project"]["slug"]
        self._saved_on_phase_1()
        conn = self.app_conn()
        conn.execute("UPDATE projects SET start_command = 'uvicorn app.main:app --host 0.0.0.0 --port 3000'")
        conn.commit()
        with mock.patch(PATCH, side_effect=fake):
            d = self.wait(self.call("post", f"/api/projects/{slug}/deploy").get_json()["deployment"]["id"])
        self.assertEqual(d["status"], "ready", d.get("error"))
        sent = json.loads(base64.b64decode(next(c for c in reversed(fake.calls) if (c["json"] or {}).get(
            "docker_compose_raw"))["json"]["docker_compose_raw"]))
        self.assertEqual(sent["services"]["app"]["entrypoint"][-1],
                         "exec uvicorn app.main:app --host 0.0.0.0 --port 3000")
        self.assertIn("Start command: uvicorn app.main:app --host 0.0.0.0 --port 3000 (from Project → Settings).",
                      "\n".join(self.logs(d["id"])))
