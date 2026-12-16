"""End-to-end check of the local Docker deployment engine through the real HTTP API.

Uploads a small Flask app (an API that computes a result, not only a page), waits for the
deployment, then checks the app's *function*: GET /api/sum?a=19&b=23 must answer {"sum": 42}.
Then deploys a broken version and checks that the failure is reported and the previous healthy
version keeps serving. Needs the local server (START-CODESKYS.bat) and Docker Desktop.

    .venv\\Scripts\\python.exe tools\\local_deploy_e2e.py [--keep]
"""
from __future__ import annotations

import io
import json
import sys
import time
import zipfile

import requests

BASE = "http://127.0.0.1:5000"
ADMIN = ("admin.local@codeskys.dev", "CodeskysLocalAdmin!2026")

APP = '''from flask import Flask, jsonify, request
app = Flask(__name__)

@app.get("/")
def home():
    return "<h1>Codeskys local engine e2e</h1><p>VERSION</p>"

@app.get("/api/sum")
def total():
    return jsonify(sum=int(request.args["a"]) + int(request.args["b"]), version="VERSION")
'''


def archive(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def login() -> requests.Session:
    s = requests.Session()
    s.headers["X-CSRF-Token"] = s.get(f"{BASE}/api/auth/me", timeout=20).json().get("csrf", "")
    r = s.post(f"{BASE}/api/auth/login", json={"email": ADMIN[0], "password": ADMIN[1]}, timeout=20)
    r.raise_for_status()
    s.headers["X-CSRF-Token"] = r.json()["csrf"]
    return s


def wait(s, slug, dep_id, limit=900) -> dict:
    end, after = time.time() + limit, 0
    while time.time() < end:
        d = s.get(f"{BASE}/api/deployments/{dep_id}", params={"after": after}, timeout=20).json()
        dep = d["deployment"]
        for ln in d.get("logs") or []:
            print(f"    [{ln['stage']}] {ln['line'][:150]}")
            after = ln["id"]
        if dep.get("status") in ("ready", "failed", "cancelled"):
            return dep
        time.sleep(3)
    raise SystemExit(f"deployment {dep_id} did not finish within {limit} s")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    s = login()
    name = f"e2e-local-{int(time.time()) % 100000}"
    v1 = {"app.py": APP.replace("VERSION", "v1"), "requirements.txt": "flask==3.0.3\ngunicorn==22.0.0\n"}
    r = s.post(f"{BASE}/api/projects/upload", data={"name": name},
               files={"file": ("app.zip", archive(v1), "application/zip")}, timeout=120)
    print("upload v1:", r.status_code, r.text[:300] if r.status_code >= 400 else "")
    r.raise_for_status()
    body = r.json()
    slug, dep_id = body["project"]["slug"], body["deployment_id"]
    dep = wait(s, slug, dep_id)
    print("v1:", dep.get("status"), dep.get("url"), dep.get("error") or "")
    results = {"v1_status": dep.get("status"), "url": dep.get("url")}
    if dep.get("status") != "ready":
        print(json.dumps(results, indent=1))
        return 1
    answer = requests.get(f"{dep['url']}/api/sum", params={"a": 19, "b": 23}, timeout=10).json()
    results["v1_function"] = answer
    assert answer == {"sum": 42, "version": "v1"}, answer

    # A broken second version: its start command fails, the healthy v1 must keep serving.
    v2 = {"app.py": "import nosuchmodule_codeskys\n" + APP.replace("VERSION", "v2"),
          "requirements.txt": v1["requirements.txt"]}
    r = s.post(f"{BASE}/api/projects/{slug}/upload", files={"file": ("app.zip", archive(v2), "application/zip")},
               timeout=120)
    print("upload v2 (broken):", r.status_code, r.text[:300] if r.status_code >= 400 else "")
    r.raise_for_status()
    dep2 = wait(s, slug, r.json()["deployment"]["id"])
    results["v2_status"], results["v2_error"] = dep2.get("status"), dep2.get("error")
    after = requests.get(f"{dep['url']}/api/sum", params={"a": 1, "b": 2}, timeout=10).json()
    results["after_failed_v2"] = after
    assert dep2.get("status") == "failed", dep2
    assert after == {"sum": 3, "version": "v1"}, after
    if "--keep" not in sys.argv:
        s.delete(f"{BASE}/api/projects/{slug}", json={"confirm": slug}, timeout=120)
    results["verdict"] = "PASS"
    print(json.dumps(results, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
