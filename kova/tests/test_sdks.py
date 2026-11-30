"""Python and JavaScript SDKs against a running local Codeskys (real HTTP, API token auth, /api/v1)."""
import importlib.util
import json
import shutil
import subprocess
import threading
import unittest
from pathlib import Path

from werkzeug.serving import make_server

from .test_platform import PlatformCase

ROOT = Path(__file__).resolve().parents[1]


def _python_sdk():
    spec = importlib.util.spec_from_file_location("codeskys", ROOT / "sdk" / "python" / "codeskys.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Sdks(PlatformCase):
    def setUp(self):
        super().setUp()
        self.as_student()
        self.create(deploy=False)
        self.token = self.call("post", "/api/tokens", {"name": "sdk"}).get_json()["token"]
        self.server = make_server("127.0.0.1", 0, self.app, threaded=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        # the worker drains deployments the way the queue worker process would
        self.worker_stop = threading.Event()

        def worker():
            while not self.worker_stop.wait(0.2):
                self.work()
        threading.Thread(target=worker, daemon=True).start()
        self.addCleanup(self.worker_stop.set)

    def test_python_sdk(self):
        sdk = _python_sdk()
        cs = sdk.Codeskys(self.url, self.token)
        self.assertEqual([p["slug"] for p in cs.projects()], ["web-app"])
        cs.set_env("web-app", "API_URL", "https://api.example.test", secret=False)
        self.assertEqual(cs.env("web-app")[0]["key"], "API_URL")
        dep = cs.deploy("web-app")
        self.assertEqual(cs.wait(dep["id"], timeout=60, every=0.3)["status"], "ready")
        self.assertFalse(cs.validate_pipeline("web-app", "version: 1\njobs: {}")["ok"])
        self.assertEqual(cs.volumes("web-app"), [])
        self.assertIn("build_minutes", cs.usage())
        with self.assertRaises(sdk.CodeskysError) as cm:
            cs.project("not-mine")
        self.assertEqual(cm.exception.status, 404)
        with self.assertRaises(sdk.CodeskysError) as cm:
            sdk.Codeskys(self.url, "kova_wrong").projects()
        self.assertEqual(cm.exception.status, 401)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_javascript_sdk(self):
        script = f"""
import {{ Codeskys, CodeskysError }} from {json.dumps((ROOT / 'sdk' / 'js' / 'codeskys.mjs').as_uri())};
const cs = new Codeskys({json.dumps(self.url)}, {json.dumps(self.token)});
const out = {{}};
out.projects = (await cs.projects()).map((p) => p.slug);
const dep = await cs.deploy("web-app");
out.status = (await cs.wait(dep.id, {{ everyMs: 300, timeoutMs: 60000 }})).status;
out.valid = (await cs.validatePipeline("web-app", "version: 1\\njobs: {{}}")).ok;
try {{ await cs.project("nope"); }} catch (e) {{ out.err = e instanceof CodeskysError ? e.status : "other"; }}
console.log(JSON.stringify(out));
"""
        r = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out, {"projects": ["web-app"], "status": "ready", "valid": False, "err": 404})
