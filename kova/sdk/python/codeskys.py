"""Codeskys Python SDK — a small client for the versioned API (/api/v1). Standard library only.

    from codeskys import Codeskys
    cs = Codeskys("https://codeskys.com", token="kova_...")        # Settings → API tokens
    for p in cs.projects(): print(p["slug"], p["production"] and p["production"]["status"])
    dep = cs.deploy("my-app"); cs.wait(dep["id"])
    cs.set_env("my-app", "API_URL", "https://api.example.com")
    run = cs.run_pipeline("my-app"); print(cs.pipeline_run("my-app", run["id"])["status"])

Every method maps to one documented endpoint (see /api/openapi.json). Errors raise CodeskysError with the
HTTP status and the server's message.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

__version__ = "1.0.0"


class CodeskysError(Exception):
    def __init__(self, status, message):
        super().__init__(f"HTTP {status}: {message}")
        self.status, self.message = status, message


class Codeskys:
    def __init__(self, base_url: str, token: str, timeout: float = 30):
        self.base = base_url.rstrip("/") + "/api/v1"
        self.token, self.timeout = token, timeout

    def request(self, method: str, path: str, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": "Bearer " + self.token, "Content-Type": "application/json", "User-Agent": f"codeskys-python/{__version__}"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:     # noqa: S310 - the user's Codeskys URL
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            try:
                msg = json.loads(exc.read()).get("error", exc.reason)
            except ValueError:
                msg = exc.reason
            raise CodeskysError(exc.code, msg if isinstance(msg, str) else json.dumps(msg)) from None

    # projects and deployments
    def projects(self):
        return self.request("GET", "/projects")["projects"]

    def project(self, slug):
        return self.request("GET", f"/projects/{slug}")["project"]

    def deploy(self, slug, branch=None):
        return self.request("POST", f"/projects/{slug}/deploy", {"branch": branch} if branch else {})["deployment"]

    def deployment(self, dep_id):
        return self.request("GET", f"/deployments/{dep_id}")["deployment"]

    def wait(self, dep_id, timeout=900, every=3):
        end = time.time() + timeout
        while time.time() < end:
            d = self.deployment(dep_id)
            if d["status"] not in ("queued", "building"):
                return d
            time.sleep(every)
        raise TimeoutError(f"deployment {dep_id} still running after {timeout} s")

    def logs(self, dep_id):
        return self.request("GET", f"/deployments/{dep_id}/logs")

    # environment
    def env(self, slug):
        return self.request("GET", f"/projects/{slug}/env")["env"]

    def set_env(self, slug, key, value, secret=True):
        return self.request("POST", f"/projects/{slug}/env", {"key": key, "value": value, "secret": secret})

    # pipelines
    def run_pipeline(self, slug, branch=None):
        return self.request("POST", f"/projects/{slug}/pipelines/runs", {"branch": branch} if branch else {})["run"]

    def pipeline_run(self, slug, run_id):
        return self.request("GET", f"/projects/{slug}/pipelines/runs/{run_id}")["run"]

    def validate_pipeline(self, slug, yaml_text):
        return self.request("POST", f"/projects/{slug}/pipelines/validate", {"yaml": yaml_text})

    # volumes, monitoring, usage
    def volumes(self, slug):
        return self.request("GET", f"/projects/{slug}/volumes")["volumes"]

    def monitoring(self, slug, range_="24h"):
        return self.request("GET", f"/projects/{slug}/monitoring?range={range_}")

    def usage(self):
        return self.request("GET", "/account/usage")
