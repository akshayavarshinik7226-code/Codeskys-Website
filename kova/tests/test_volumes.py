"""Persistent volumes: API rules and limits, compose attachment, real persistence across `docker compose` down/up,
and the host agent (size, encrypted backup/restore, removal of only the listed unused volumes)."""
import importlib.util
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

import yaml
from cryptography.fernet import Fernet

from kova import composegen
from kova.db import connect

from .test_platform import PlatformCase

ROOT = Path(__file__).resolve().parents[1]
TOOL = "python:3.12-alpine"


def _docker_ready():
    try:
        return shutil.which("docker") is not None and subprocess.run(["docker", "image", "inspect", TOOL],
                                                                    capture_output=True, timeout=30).returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _agent():
    spec = importlib.util.spec_from_file_location("cs_vol_agent", ROOT / "infra" / "volumes" / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _service_doc():
    return composegen.generate_service(slug="web-app", deployment=3, app_context="https://github.com/a/b.git#" + "a" * 40,
                                       port=3000)


class Api(PlatformCase):
    def setUp(self):
        super().setUp()
        self.app.config["METRICS_INGEST_TOKEN"] = "v" * 32
        self.app.config["VOLUMES_ENABLED"] = True
        self.as_student()
        self.create(deploy=False)

    def test_rules_limits_and_protection(self):
        base = "/api/projects/web-app/volumes"
        for mount in ("/etc", "/", "/data/../etc", "/run/secrets", "relative"):
            self.assertEqual(self.call("post", base, {"name": "x", "mount_path": mount}).status_code, 422, mount)
        self.assertEqual(self.call("post", base, {"name": "data", "mount_path": "/data", "size_mb": 600}).status_code, 402)
        r = self.call("post", base, {"name": "data", "mount_path": "/data", "size_mb": 256})
        self.assertEqual(r.status_code, 201, r.get_json())
        vid = r.get_json()["volume"]["id"]
        self.assertEqual(r.get_json()["volume"]["docker_name"], "csv-web-app-data")
        self.assertEqual(self.call("post", base, {"name": "more", "mount_path": "/srv/x"}).status_code, 402)   # free: 1 volume
        self.assertEqual(self.call("delete", f"{base}/{vid}", {"confirm": "data"}).status_code, 409)           # protected
        self.assertEqual(self.call("patch", f"{base}/{vid}", {"protected": False}).status_code, 200)
        self.assertEqual(self.call("delete", f"{base}/{vid}", {"confirm": "wrong"}).status_code, 422)
        self.assertEqual(self.call("delete", f"{base}/{vid}", {"confirm": "data"}).status_code, 200)
        h = {"Authorization": "Bearer " + "v" * 32}
        self.assertEqual(self.client.get("/api/internal/volumes").status_code, 401)
        self.assertEqual(self.client.get("/api/internal/volumes", headers=h).get_json()["delete"], ["csv-web-app-data"])
        self.client.post("/api/internal/volumes/report", json={"removed": ["csv-web-app-data"]}, headers=h)
        self.assertEqual(self.client.get("/api/internal/volumes", headers=h).get_json()["delete"], [])

    def test_size_report_alert_and_project_delete(self):
        self.call("post", "/api/projects/web-app/volumes", {"name": "data", "mount_path": "/data", "size_mb": 64})
        h = {"Authorization": "Bearer " + "v" * 32}
        self.client.post("/api/internal/volumes/report", json={"sizes": {"csv-web-app-data": 70 * 1048576}}, headers=h)
        v = self.client.get("/api/projects/web-app/volumes").get_json()["volumes"][0]
        self.assertEqual(v["used_bytes"], 70 * 1048576)
        conn = self.app_conn()
        self.assertEqual(conn.execute("SELECT kind FROM monitor_alerts").fetchone()[0], "volume")
        self.assertEqual(self.call("delete", "/api/projects/web-app", {"confirm": "web-app"}).status_code, 200)
        self.assertEqual(self.client.get("/api/internal/volumes", headers=h).get_json()["delete"], ["csv-web-app-data"])

    def test_compose_attachment(self):
        doc = composegen.with_volumes(_service_doc(), volumes=[("csv-web-app-data", "/data")])
        self.assertEqual(doc["services"]["app"]["volumes"], [{"type": "volume", "source": "csv-web-app-data", "target": "/data"}])
        self.assertIn("csv-web-app-data", doc["volumes"])
        for bad in ([("csv-x", "/data"), ("csv-y", "/data")], [("bad name!", "/data")], [("csv-x", "/data/../etc")]):
            with self.assertRaises(composegen.ComposeError):
                composegen.with_volumes(_service_doc(), volumes=bad)

    def test_off_by_default(self):
        self.app.config["VOLUMES_ENABLED"] = False
        r = self.call("post", "/api/projects/web-app/volumes", {"name": "data", "mount_path": "/data"})
        self.assertEqual(r.status_code, 409)
        self.assertFalse(self.client.get("/api/projects/web-app/volumes").get_json()["enabled"])

    def test_outsiders_and_viewers(self):
        from kova.users import create_user
        c = connect(self.app.config["DATABASE"])
        create_user(c, "o@example.test", "O", "outsider-pass-12345")
        c.close()
        o = self.app.test_client()
        self.login("o@example.test", "outsider-pass-12345", client=o)
        self.assertEqual(o.get("/api/projects/web-app/volumes").status_code, 404)
        r = o.post("/api/projects/web-app/volumes", json={"name": "x", "mount_path": "/data"}, headers={"X-CSRF-Token": self.csrf(o)})
        self.assertEqual(r.status_code, 404)


@unittest.skipUnless(_docker_ready(), "Docker or python:3.12-alpine is not available")
class RealDocker(PlatformCase):
    def test_data_survives_a_redeploy_with_docker_compose(self):
        doc = composegen.with_volumes(_service_doc(), volumes=[("csv-web-app-data", "/data")])
        app = doc["services"]["app"]
        app.pop("build", None)
        app.pop("depends_on", None)
        app.update(image=TOOL, command=["sh", "-c", "cat /data/f 2>/dev/null || echo none; echo persisted > /data/f"])
        app.pop("expose", None)
        app["read_only"] = False
        path = Path(tempfile.mkdtemp()) / "compose.yml"
        path.write_text(yaml.safe_dump(doc))
        proj = "csvoltest"
        run = lambda *a: subprocess.run(["docker", "compose", "-p", proj, "-f", str(path), *a], capture_output=True, text=True, timeout=300)
        self.addCleanup(run, "down", "-v")
        first = run("run", "--rm", "app")
        self.assertIn("none", first.stdout, first.stderr)
        self.assertEqual(run("down").returncode, 0)                               # the deployment goes away, data stays
        second = run("run", "--rm", "app")
        self.assertIn("persisted", second.stdout, second.stderr)

    def test_agent_backup_restore_and_guarded_removal(self):
        agent = _agent()
        key = Path(tempfile.mkdtemp()) / "k"
        key.write_bytes(Fernet.generate_key())
        os.environ["CODESKYS_PLATFORM_BACKUP_KEY_FILE"] = str(key)
        self.addCleanup(os.environ.pop, "CODESKYS_PLATFORM_BACKUP_KEY_FILE", None)
        name = "csv-agent-test-data"
        subprocess.run(["docker", "volume", "rm", "-f", name], capture_output=True)
        self.addCleanup(subprocess.run, ["docker", "volume", "rm", "-f", name], capture_output=True)
        subprocess.run(["docker", "run", "--rm", "-v", f"{name}:/v", TOOL, "sh", "-c", "mkdir -p /v/a && echo hello > /v/a/f.txt"],
                       check=True, capture_output=True)
        self.assertGreater(agent.size(name), 0)
        f = agent.backup(name, Path(tempfile.mkdtemp()))
        self.assertEqual(agent.verify(f)["files"], 1)
        with self.assertRaises(RuntimeError):
            agent.restore(name, f)                                               # not empty without --force
        subprocess.run(["docker", "volume", "rm", name], check=True, capture_output=True)
        agent.restore(name, f)
        out = subprocess.run(["docker", "run", "--rm", "-v", f"{name}:/v:ro", TOOL, "cat", "/v/a/f.txt"], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "hello")
        busy = subprocess.run(["docker", "run", "-d", "-v", f"{name}:/v", TOOL, "sleep", "60"], capture_output=True, text=True).stdout.strip()
        self.addCleanup(subprocess.run, ["docker", "rm", "-f", busy], capture_output=True)
        with self.assertRaises(RuntimeError):
            agent.restore(name, f, force=True)                                   # in use
        with self.assertRaises(RuntimeError):
            agent.size("not-ours")
        # sync against this website: the listed volume is in use, so it is kept
        from werkzeug.serving import make_server
        self.app.config["METRICS_INGEST_TOKEN"] = "z" * 32
        conn = self.app_conn()
        self.as_student()
        self.create(deploy=False)
        pid = conn.execute("SELECT id FROM projects WHERE slug = 'web-app'").fetchone()[0]
        conn.execute("INSERT INTO deleted_volume_names (name, project_slug, deleted_at) VALUES ('test-data', 'agent', 'x')")
        conn.execute("INSERT INTO project_volumes (project_id, name, mount_path, size_mb, status, protected, created_at) "
                     "VALUES (?, 'keep', '/data', 64, 'active', 1, 'x')", (pid,))
        conn.commit()
        srv = make_server("127.0.0.1", 0, self.app, threaded=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        url = f"http://127.0.0.1:{srv.server_port}"
        res = agent.sync(url, "z" * 32)
        self.assertEqual(res["still_in_use"], [name])
        subprocess.run(["docker", "rm", "-f", busy], capture_output=True)
        res = agent.sync(url, "z" * 32)
        self.assertEqual(res["removed"], [name])
        self.assertFalse(agent.exists(name))
