"""CI/CD pipelines: codeskys.yml validation, and real runs on the pipeline runner against the local Docker daemon
(DAG, secrets masked, cache, artifacts, approvals, retries, timeout, cancel, isolation, schedule, push trigger, authz)."""
import importlib.util
import io
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path

from kova import jobs, pipelines
from kova.db import connect
from kova.users import create_user

from .test_platform import PlatformCase

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "python:3.12-alpine"
TOKEN = "t" * 32


def _docker_ready():
    try:
        return shutil.which("docker") is not None and subprocess.run(
            ["docker", "image", "inspect", IMAGE], capture_output=True, timeout=30).returncode == 0
    except Exception:  # noqa: BLE001
        return False


def _runner_module():
    spec = importlib.util.spec_from_file_location("cs_pl_runner", ROOT / "infra" / "pipelines" / "runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def source_tar(files):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tar.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


YAML = f"""
version: 1
on: {{push: {{branches: [main]}}, manual: true}}
variables: {{GREETING: hello}}
jobs:
  build:
    stage: build
    image: {IMAGE}
    network: false
    secrets: [API_TOKEN]
    run:
      - mkdir -p dist && echo "$GREETING $(cat app.txt)" > dist/out.txt
      - echo "token=$API_TOKEN"
      - echo "uid=$(id -u)"
      - echo cached > /cache/marker
    artifacts: [dist]
  test:
    stage: test
    needs: [build]
    image: {IMAGE}
    network: false
    run: ["grep -q 'hello world' dist/out.txt", "cat /cache/marker"]
  deploy:
    stage: deploy
    needs: [test]
    deploy: true
    approval: true
"""


class Validation(unittest.TestCase):
    cfg = {"PIPELINE_IMAGES": IMAGE}

    def test_good_config(self):
        c = pipelines.parse(YAML, self.cfg)
        self.assertEqual(list(c["jobs"]), ["build", "test", "deploy"])
        self.assertEqual(c["jobs"]["deploy"]["environment"], "production")

    def test_documented_examples_are_valid(self):
        for name in ("frontend", "backend", "fullstack"):
            pipelines.parse((ROOT / "docs" / "pipelines" / f"{name}.yml").read_text(), {})

    def test_problems_are_all_reported(self):
        bad = f"""
version: 2
on: {{schedule: "nope"}}
jobs:
  a: {{image: evil:latest, run: [x], needs: [b]}}
  b: {{needs: [a], run: [y], image: {IMAGE}}}
  c: {{deploy: true, run: [z]}}
  D: {{run: [x]}}
"""
        with self.assertRaises(pipelines.PipelineError) as cm:
            pipelines.parse(bad, self.cfg)
        msg = str(cm.exception)
        for part in ("version: 1", "cron", "not available", "deploy job", "job name 'D'", "cycle"):
            self.assertIn(part, msg)
        with self.assertRaises(pipelines.PipelineError):
            pipelines.parse("jobs: [", self.cfg)

    def test_runner_drops_escaping_paths(self):
        r = _runner_module()
        dest = Path(tempfile.mkdtemp())
        r._safe_extract(source_tar({"ok.txt": b"1", "../evil.txt": b"2", "/abs.txt": b"3"}), dest / "ws")
        self.assertTrue((dest / "ws" / "ok.txt").exists())
        self.assertFalse((dest / "evil.txt").exists())
        with self.assertRaises(r.RunnerError):
            r.docker_args({"job_key": "a", "image": "x;rm -rf /", "cache_key": "p1"}, dest)


@unittest.skipUnless(_docker_ready(), "Docker or the python:3.12-alpine image is not available")
class RealPipelines(PlatformCase):
    @classmethod
    def setUpClass(cls):
        cls.runner = _runner_module()
        cls.workdir = Path(tempfile.mkdtemp())
        cls.server = cls.runner.serve("127.0.0.1", 0, TOKEN, cls.workdir)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        subprocess.run(["docker", "volume", "rm", "-f", "codeskys-pl-cache-p1"], capture_output=True)

    def setUp(self):
        super().setUp()
        self.app.config.update(PIPELINES_RUNNER_URL=f"http://127.0.0.1:{self.server.server_address[1]}",
                               PIPELINES_RUNNER_TOKEN=TOKEN, PIPELINE_IMAGES=IMAGE, PIPELINE_RETRY_DELAY=0)
        self.statuses = []
        orig_source, orig_status = pipelines.SOURCE, pipelines.STATUS
        pipelines.SOURCE = lambda conn, cfg, project, run: source_tar({"app.txt": b"world"})
        pipelines.STATUS = lambda conn, cfg, project, run, state: self.statuses.append(state)
        self.addCleanup(setattr, pipelines, "SOURCE", orig_source)
        self.addCleanup(setattr, pipelines, "STATUS", orig_status)
        self.as_student()
        self.create(deploy=False)

    def save(self, text):
        r = self.call("put", "/api/projects/web-app/pipelines/config", {"yaml": text})
        self.assertEqual(r.status_code, 200, r.get_json())

    def start(self):
        r = self.call("post", "/api/projects/web-app/pipelines/runs")
        self.assertEqual(r.status_code, 201, r.get_json())
        return r.get_json()["run"]["id"]

    def drain(self):
        for _ in range(10):
            if not jobs.drain(self.app.config["DATABASE"], self.app.config):
                break

    def run_json(self, run_id):
        return self.client.get(f"/api/projects/web-app/pipelines/runs/{run_id}").get_json()["run"]

    def test_full_run_with_secrets_cache_artifacts_and_approval(self):
        self.save(YAML)
        self.assertEqual(self.call("put", "/api/projects/web-app/pipelines/secrets",
                                   {"key": "API_TOKEN", "value": "sup3r-s3cret"}).status_code, 200)
        run_id = self.start()
        self.drain()
        run = self.run_json(run_id)
        jobs_ = {j["name"]: j for j in run["jobs"]}
        self.assertEqual(jobs_["build"]["status"], "success", jobs_["build"]["log"])
        self.assertEqual(jobs_["test"]["status"], "success", jobs_["test"]["log"])
        self.assertIn("token=***", jobs_["build"]["log"])
        self.assertNotIn("sup3r-s3cret", jobs_["build"]["log"])
        self.assertIn("uid=65534", jobs_["build"]["log"])
        self.assertIn("cached", jobs_["test"]["log"])                         # dependency cache shared
        self.assertEqual(jobs_["deploy"]["status"], "waiting_approval")
        art = jobs_["build"]["artifact"]
        data = self.client.get(f"/api/projects/web-app/pipelines/artifacts/{art['id']}").data
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            self.assertEqual(t.extractfile("dist/out.txt").read().strip(), b"hello world")
        r = self.call("post", f"/api/projects/web-app/pipelines/runs/{run_id}/jobs/{jobs_['deploy']['id']}/approve")
        self.assertEqual(r.status_code, 200, r.get_json())
        self.drain()
        run = self.run_json(run_id)
        self.assertEqual(run["status"], "success")
        dep = next(j for j in run["jobs"] if j["name"] == "deploy")["deployment_id"]
        self.assertEqual(self.wait(dep)["status"], "ready")
        self.assertEqual(self.statuses[0], "pending")
        self.assertEqual(self.statuses[-1], "success")

    def test_failure_skips_dependents_notifies_and_retry(self):
        self.save(f"""
version: 1
jobs:
  flaky: {{image: {IMAGE}, network: false, retries: 1, run: ["test -f flag || (touch flag; echo first; exit 3)"]}}
  broken: {{image: {IMAGE}, network: false, needs: [flaky], run: ["echo boom; exit 7"]}}
  after: {{image: {IMAGE}, network: false, needs: [broken], run: ["echo never"]}}
""")
        run_id = self.start()
        self.drain()
        run = self.run_json(run_id)
        j = {x["name"]: x for x in run["jobs"]}
        self.assertEqual((j["flaky"]["status"], j["flaky"]["attempt"]), ("success", 1))
        self.assertEqual((j["broken"]["status"], j["broken"]["exit_code"]), ("failed", 7))
        self.assertEqual(j["after"]["status"], "skipped")
        self.assertEqual(run["status"], "failed")
        self.assertEqual(self.statuses[-1], "failed")
        notes = [n["title"] for n in self.client.get("/api/notifications").get_json()["notifications"]]
        self.assertTrue(any("failed" in t for t in notes), notes)
        self.assertEqual(self.call("post", f"/api/projects/web-app/pipelines/runs/{run_id}/retry").status_code, 200)
        self.drain()
        self.assertEqual(self.run_json(run_id)["status"], "failed")       # still broken, but it ran again

    def test_timeout_and_isolation(self):
        self.save(f"""
version: 1
jobs:
  iso:
    image: {IMAGE}
    network: false
    run:
      - "touch /etc/x 2>/dev/null && echo ROOT_WRITABLE || echo ro-root"
      - "grep CapEff /proc/self/status"
      - "wget -q -T 3 http://example.com -O /dev/null 2>/dev/null && echo NET || echo no-net"
  slow: {{image: {IMAGE}, network: false, timeout: 10, needs: [iso], run: ["sleep 60"]}}
""")
        run_id = self.start()
        self.drain()
        j = {x["name"]: x for x in self.run_json(run_id)["jobs"]}
        self.assertIn("ro-root", j["iso"]["log"])
        self.assertIn("CapEff:\t0000000000000000", j["iso"]["log"])
        self.assertIn("no-net", j["iso"]["log"])
        self.assertEqual(j["slow"]["status"], "failed")
        self.assertIn("timeout", j["slow"]["log"])

    def test_cancel_a_running_job(self):
        self.save(f"version: 1\njobs:\n  long: {{image: {IMAGE}, network: false, run: ['sleep 120']}}\n")
        run_id = self.start()
        t = threading.Thread(target=self.drain)
        t.start()
        conn = self.app_conn()
        for _ in range(100):
            if conn.execute("SELECT status FROM pipeline_jobs").fetchone()[0] == "running":
                break
            time.sleep(0.2)
        time.sleep(2)
        self.assertEqual(self.call("post", f"/api/projects/web-app/pipelines/runs/{run_id}/cancel").status_code, 200)
        t.join(60)
        self.assertFalse(t.is_alive())
        run = self.run_json(run_id)
        self.assertEqual((run["status"], run["jobs"][0]["status"]), ("cancelled", "cancelled"))

    def test_schedule_push_trigger_and_authorization(self):
        self.save(f"version: 1\non: {{push: {{branches: [main]}}, schedule: '*/5 * * * *'}}\n"
                  f"jobs:\n  t: {{image: {IMAGE}, network: false, run: ['echo ok']}}\n")
        conn = self.app_conn()
        project = conn.execute("SELECT * FROM projects WHERE slug = 'web-app'").fetchone()
        self.assertIsNone(pipelines.on_push(conn, self.app.config, project, "feature-x", "a" * 40, "github"))
        self.assertIsNotNone(pipelines.on_push(conn, self.app.config, project, "main", "a" * 40, "github"))
        from datetime import datetime, timezone
        at = datetime.now(timezone.utc).replace(minute=10, second=0, microsecond=0)
        self.assertEqual(pipelines.sweep(conn, self.app.config, at), 1)
        self.assertEqual(pipelines.sweep(conn, self.app.config, at), 0)       # once per minute
        self.drain()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM pipeline_runs WHERE status = 'success'").fetchone()[0], 2)
        c2 = connect(self.app.config["DATABASE"])
        create_user(c2, "out@example.test", "Out", "outsider-pass-12345")
        c2.close()
        out = self.app.test_client()
        self.login("out@example.test", "outsider-pass-12345", client=out)
        self.assertEqual(out.get("/api/projects/web-app/pipelines").status_code, 404)
        r = out.post("/api/projects/web-app/pipelines/runs", json={}, headers={"X-CSRF-Token": self.csrf(out)})
        self.assertEqual(r.status_code, 404)

    def test_unavailable_without_a_runner(self):
        self.save(YAML)
        self.app.config.update(PIPELINES_RUNNER_URL="")
        r = self.call("post", "/api/projects/web-app/pipelines/runs")
        self.assertEqual(r.status_code, 409)
        self.assertIn("not available", r.get_json()["error"])
        self.assertFalse(self.client.get("/api/projects/web-app/pipelines").get_json()["available"])
