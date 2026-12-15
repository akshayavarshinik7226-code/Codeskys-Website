"""Local Docker backend (kova/localdocker.py): the engine's Coolify contract on this machine's Docker.

The engine path is tested through a real upload with a fake backend; LocalDocker itself with the
docker CLI mocked (no Docker needed). tools/local_deploy_e2e.py is the real build-and-run check.
"""
import base64
import io
import json
import tarfile
import tempfile
import shutil
import unittest
from pathlib import Path
from unittest import mock

from kova import engine, localdocker, uploads
from kova.db import connect
from .test_upload_builds import FLASK, UploadBuildCase
from .test_coolify import FakeCoolify


def _doc(env=None, deployment=7):
    app = {"build": {"context": "https://github.com/a/b.git#" + "0" * 40, "dockerfile_inline": "FROM x"},
           "environment": {"PORT": "8000", **(env or {})}, "expose": ["8000"], "mem_limit": "512M", "cpus": 0.5,
           "labels": {"codeskys.deployment": str(deployment), "codeskys.role": "app", "codeskys.project": "demo"}}
    return {"services": {"app": app}}


def _raw(doc):
    return base64.b64encode(json.dumps(doc).encode()).decode()


class FakeLocal:
    """Answers like LocalDocker after a build: starting, then running (or a failed build)."""

    def __init__(self, fail_build="", restore=None):
        self.calls, self.statuses = [], ["starting:building", "running:healthy"]
        self.fail_build, self.restore, self.healthy = fail_build, restore, []
        self.meta = {}

    def __call__(self, app_config):                 # stands in for the LocalDocker class
        return self

    def create_service(self, body):
        self.calls.append(("create", body))
        self.meta = {"name": body["name"], "description": body["description"]}
        return "loc0123456789abcdef"

    def update_service(self, uuid, body):
        self.calls.append(("update", body))

    def bulk_envs(self, uuid, envs):
        self.calls.append(("envs", envs))

    def get_app(self, uuid):
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return {"name": self.meta["name"], "description": self.meta["description"], "status": status,
                "applications": [{"name": "app", "status": status}], "databases": []}

    def run_app(self, uuid):
        self.calls.append(("run", uuid))

    def build_lines(self, uuid, start):
        return ["#5 RUN pip install -r requirements.txt", "Successfully installed flask-3.0.3"][start:]

    def build_failure(self, uuid):
        return self.fail_build

    def restore_previous(self, uuid, dep_id):
        self.calls.append(("restore", dep_id))
        return self.restore

    def mark_healthy(self, uuid, dep_id):
        self.healthy.append(dep_id)

    def stop_app(self, uuid):
        self.calls.append(("stop", uuid))

    def app_logs(self, uuid, lines=200):
        return {"logs": ""}


class LocalEngineTest(UploadBuildCase):
    def setUp(self):
        super().setUp()
        self.app.config.update(LOCAL_DOCKER=True, LOCAL_DOCKER_PORT_BASE=20000)

    def deploy_local(self, fake):
        with mock.patch("kova.localdocker.LocalDocker", fake), \
             mock.patch("kova.engine.requests.request", side_effect=FakeCoolify()):
            r = self.upload(FLASK)
            self.assertEqual(r.status_code, 201, r.get_json())
            return self.wait(r.get_json()["deployment_id"]), r.get_json()["project"]

    def test_local_docker_is_the_real_engine(self):
        conn = connect(self.app.config["DATABASE"])
        self.assertEqual(engine.active_provider(conn, self.app.config), engine.COOLIFY)
        api, s = engine.client_for(conn, self.app.config)
        self.assertIsInstance(api, localdocker.LocalDocker)
        self.assertTrue(s["local"])
        self.app.config["LOCAL_DOCKER"] = False
        self.assertNotEqual(engine.coolify_settings(conn, self.app.config).get("local"), True)
        conn.close()

    def test_upload_builds_runs_and_streams_build_output(self):
        fake = FakeLocal()
        dep, project = self.deploy_local(fake)
        self.assertEqual(dep["status"], "ready", self.logs(dep["id"]))
        url = f"http://127.0.0.1:{20000 + project['id']}"
        self.assertEqual(dep["url"], url)
        created = next(body for kind, body in fake.calls if kind == "create")
        self.assertEqual(created["urls"], [{"name": "app", "url": f"{url}:8000"}])
        self.assertIn(("run", "loc0123456789abcdef"), fake.calls)
        logs = self.logs(dep["id"])
        self.assertIn("#5 RUN pip install -r requirements.txt", logs)
        self.assertIn("Successfully installed flask-3.0.3", logs)
        self.assertEqual(fake.healthy, [dep["id"]])            # kept as a version that can be restored

    def test_failed_build_keeps_the_previous_version_live(self):
        fake = FakeLocal(fail_build="ERROR: failed to solve: process \"pip install\" did not complete",
                         restore={"deployment": 3, "image": "codeskys-local/upload-app:d3"})
        dep, _ = self.deploy_local(fake)
        self.assertEqual(dep["status"], "failed")
        self.assertIn("The build failed: ERROR: failed to solve", dep["error"])
        self.assertIn("The previous version is still live.", dep["error"])
        self.assertIn(("restore", dep["id"]), fake.calls)
        self.assertTrue(any("deployment 3" in line and "running again" in line for line in self.logs(dep["id"])))

    def test_failed_build_without_previous_version(self):
        fake = FakeLocal(fail_build="npm ERR! missing script: build", restore=None)
        dep, _ = self.deploy_local(fake)
        self.assertEqual(dep["status"], "failed")
        self.assertNotIn("still live", dep["error"])


class LocalDockerUnitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.cfg = {"INSTANCE_DIR": self.tmp, "DATABASE": f"{self.tmp}/k.db", "SECRET_KEY": "s",
                    "UPLOAD_DIR": f"{self.tmp}/uploads", "LOCAL_DOCKER_PORT_BASE": 20000}
        self.api = localdocker.LocalDocker(self.cfg)
        localdocker._builds.clear()

    def service(self, doc, envs=None):
        uuid = self.api.create_service({"name": "demo", "description": "Managed by Codeskys",
                                        "docker_compose_raw": _raw(doc),
                                        "urls": [{"name": "app", "url": "http://127.0.0.1:20004:8000"}]})
        if envs:
            self.api.bulk_envs(uuid, [{"key": k, "value": v} for k, v in envs.items()])
        return uuid

    def test_compose_published_on_loopback_only_with_a_tag_per_deployment(self):
        uuid = self.service(_doc({"API_KEY": "${API_KEY}", "PLAIN": "x"}), {"API_KEY": "pa$$word${HOME}"})
        path, release = self.api._write_compose(uuid, self.api._meta(uuid))
        app = json.loads(Path(path).read_text())["services"]["app"]
        self.assertEqual(app["ports"], ["127.0.0.1:20004:8000"])
        self.assertEqual(app["image"], "codeskys-local/demo:d7")
        self.assertEqual(release["image"], "codeskys-local/demo:d7")
        # The value is passed literally: compose must not expand $... inside it.
        self.assertEqual(app["environment"]["API_KEY"], "pa$$$$word$${HOME}")
        self.assertEqual(app["environment"]["PLAIN"], "x")
        self.assertEqual(app["mem_limit"], "512M")             # limits and hardening unchanged

    def test_upload_context_is_the_archive_on_disk_and_the_token_is_checked(self):
        doc = _doc()
        root = uploads.upload_root(self.cfg) / "5"
        root.mkdir(parents=True)
        tar_path, sha_path, _ = uploads._source_files(self.cfg, 5, 12)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            data = b"print('hi')\n"
            info = tarfile.TarInfo("app.py")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        tar_path.write_bytes(buf.getvalue())
        sha_path.write_text(uploads._digest(tar_path))
        token = uploads.build_source_token(self.cfg, 12, sha_path.read_text())
        doc["services"]["app"]["build"]["context"] = f"http://127.0.0.1:5000/internal/build-source/12/{token}.tar.gz"
        uuid = self.service(doc)
        path, _ = self.api._write_compose(uuid, self.api._meta(uuid))
        context = json.loads(Path(path).read_text())["services"]["app"]["build"]["context"]
        self.assertEqual((Path(context) / "app.py").read_bytes(), b"print('hi')\n")
        bad = _doc()
        bad["services"]["app"]["build"]["context"] = ("http://127.0.0.1:5000/internal/build-source/12/"
                                                      + "A" * 43 + ".tar.gz")
        uuid2 = self.service(bad)
        with self.assertRaises(localdocker.LocalDockerError):
            self.api._write_compose(uuid2, self.api._meta(uuid2))

    def test_status_follows_the_containers(self):
        uuid = self.service(_doc())
        cases = [([], "exited"),
                 ([{"Service": "app", "State": "running", "Health": ""}], "running:healthy"),
                 ([{"Service": "app", "State": "running", "Health": "unhealthy"}], "degraded:unhealthy"),
                 ([{"Service": "app", "State": "restarting", "Health": ""}], "exited:unhealthy")]
        for containers, expected in cases:
            with mock.patch.object(self.api, "_ps", return_value=containers):
                self.assertEqual(self.api.get_app(uuid)["status"], expected, containers)
        localdocker._builds[uuid] = {"done": False}
        with mock.patch.object(self.api, "_ps", return_value=[]):
            self.assertEqual(self.api.get_app(uuid)["status"], "starting:building")

    def test_ownership_fields_match_what_the_engine_checks(self):
        uuid = self.service(_doc())
        with mock.patch.object(self.api, "_ps", return_value=[{"Service": "app", "State": "running"}]):
            remote = self.api.get_app(uuid)
        self.assertEqual(remote["name"], "demo")
        self.assertFalse(remote["connect_to_docker_network"])
        self.assertEqual(remote["applications"][0]["fqdn"], "http://127.0.0.1:20004")

    def test_refuses_a_build_that_does_not_fit_in_memory(self):
        uuid = self.service(_doc())
        with mock.patch("kova.localdocker.engine_info", return_value={"ok": True, "memory_mb": 1024}), \
             mock.patch("kova.localdocker.reserved_mb", return_value=400):
            with self.assertRaisesRegex(engine.CoolifyError, "Not enough memory"):
                self.api.run_app(uuid)
        with mock.patch("kova.localdocker.engine_info", return_value={"ok": False}):
            with self.assertRaisesRegex(engine.CoolifyError, "Docker engine is not running"):
                self.api.run_app(uuid)

    def test_build_failure_reports_the_error_lines(self):
        localdocker._builds["locx"] = {"done": True, "code": 1, "lines": [
            "#7 [3/5] RUN npm ci", "npm ERR! code ERESOLVE", "npm ERR! peer dep conflict", "", "exit code: 1"]}
        self.assertIn("npm ERR! code ERESOLVE", self.api.build_failure("locx"))
        localdocker._builds["locy"] = {"done": True, "code": 0, "lines": ["ok"]}
        self.assertEqual(self.api.build_failure("locy"), "")

    def test_restore_uses_only_an_earlier_healthy_release(self):
        uuid = self.service(_doc())
        meta = self.api._meta(uuid)
        meta["releases"] = [{"deployment": 3, "image": "codeskys-local/demo:d3", "healthy": True},
                            {"deployment": 4, "image": "codeskys-local/demo:d4", "healthy": False},
                            {"deployment": 5, "image": "codeskys-local/demo:d5", "healthy": True}]
        self.api._save(uuid, meta)
        with mock.patch.object(self.api, "start_release", side_effect=lambda u, d: {"deployment": d}) as start:
            self.assertEqual(self.api.restore_previous(uuid, 5), {"deployment": 3})
            start.assert_called_once_with(uuid, 3)
        meta["releases"] = [{"deployment": 5, "image": "codeskys-local/demo:d5", "healthy": True}]
        self.api._save(uuid, meta)
        self.assertIsNone(self.api.restore_previous(uuid, 5))

    def test_delete_removes_only_exact_validated_image_tags(self):
        uuid = self.service(_doc())
        meta = self.api._meta(uuid)
        meta["releases"] = [{"deployment": 3, "image": "codeskys-local/demo:d3"},
                            {"deployment": 4, "image": "codeskys-local/*"},        # never a pattern
                            {"deployment": 5, "image": ""}]
        self.api._save(uuid, meta)
        with mock.patch("kova.localdocker._run") as run:
            self.api.delete_app(uuid)
        removed = [c.args[0] for c in run.call_args_list if c.args[0][:2] == ["image", "rm"]]
        self.assertEqual(removed, [["image", "rm", "codeskys-local/demo:d3"]])
        self.assertFalse((Path(self.tmp) / "localdocker" / uuid).exists())

    def test_invalid_service_ids_are_refused(self):
        for bad in ("../x", "loc", "", "locZZZZZZZZZZZZZZZZ"):
            with self.assertRaises(localdocker.LocalDockerError):
                self.api._dir(bad)

    def test_memory_units(self):
        self.assertEqual(localdocker._mem_mb("512M"), 512)
        self.assertEqual(localdocker._mem_mb("1g"), 1024)
        self.assertEqual(localdocker._mem_mb("52.85M"), 52)
        self.assertEqual(localdocker._mem_mb("2048K"), 2)
