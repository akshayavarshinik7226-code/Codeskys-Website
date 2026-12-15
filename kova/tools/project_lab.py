"""Project Testing Lab driver: deploy a real project archive through the running local Codeskys API.

    .venv\\Scripts\\python.exe tools\\project_lab.py upload <zip> <name>        -> new project, first run
    .venv\\Scripts\\python.exe tools\\project_lab.py plan <slug> <plan.json>    -> save an approved job plan
    .venv\\Scripts\\python.exe tools\\project_lab.py run <slug>                 -> run the job again
    .venv\\Scripts\\python.exe tools\\project_lab.py results <deployment id>    -> print the recorded results

Uses the local administrator account (tools/local_setup.py). Prints the deployment log while it runs.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from local_deploy_e2e import BASE, login  # noqa: E402


def follow(s, dep_id, limit=3600) -> dict:
    end, after = time.time() + limit, 0
    while time.time() < end:
        d = s.get(f"{BASE}/api/deployments/{dep_id}", params={"after": after}, timeout=30).json()
        for ln in d.get("logs") or []:
            print(f"  [{ln['stage']}] {ln['line'][:220]}")
            after = ln["id"]
        if d["deployment"]["status"] not in ("queued", "building"):
            return d["deployment"]
        time.sleep(2)
    raise SystemExit("timed out")


def main(argv) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    s = login()
    cmd = argv[1]
    if cmd == "upload":
        data = Path(argv[2]).read_bytes()
        r = s.post(f"{BASE}/api/projects/upload", data={"name": argv[3]},
                   files={"file": (Path(argv[2]).name, data, "application/zip")}, timeout=300)
        print("upload:", r.status_code)
        if r.status_code >= 400:
            print(json.dumps(r.json(), indent=1)[:3000])
            return 1
        body = r.json()
        print("project:", body["project"]["slug"], "deployment:", body["deployment_id"])
        dep = follow(s, body["deployment_id"])
    elif cmd == "plan":
        r = s.put(f"{BASE}/api/projects/{argv[2]}/job/plan", json=json.loads(Path(argv[3]).read_text()), timeout=30)
        print("plan:", r.status_code, json.dumps(r.json())[:600])
        return 0 if r.ok else 1
    elif cmd == "run":
        r = s.post(f"{BASE}/api/projects/{argv[2]}/job/run", timeout=30)
        print("run:", r.status_code, r.text[:300])
        if not r.ok:
            return 1
        dep = follow(s, r.json()["deployment_id"])
    elif cmd == "results":
        print(json.dumps(s.get(f"{BASE}/api/deployments/{argv[2]}/results", timeout=30).json(), indent=1)[:20000])
        return 0
    else:
        raise SystemExit(__doc__)
    print("RESULT:", dep["status"], dep.get("error") or "")
    return 0 if dep["status"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
