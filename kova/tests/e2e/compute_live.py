"""End-to-end check of Cloud compute metrics on a real container (needs Docker and the installed Chrome).

    python tests/e2e/compute_live.py [--out DIR]

Starts a throwaway, resource-limited container labelled cs-v4-test=1, a local Codeskys with a project mapped to
it, runs the real host collector (infra/metrics/collector.py) against the ingest endpoint, then opens the
project's Cloud compute page and checks the live values and the 15 s auto-refresh. Removes the container.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ["KOVA_INSTANCE_DIR"] = tempfile.mkdtemp()

from werkzeug.serving import make_server  # noqa: E402

from kova import create_app, jobs  # noqa: E402
from kova.db import connect  # noqa: E402
from kova.users import create_user  # noqa: E402

PW = "Compute-pass-12345!"
REF = "qa9compute7x"
TOKEN = "t" * 40


def collector():
    spec = importlib.util.spec_from_file_location("cs_collector", ROOT / "infra" / "metrics" / "collector.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=tempfile.mkdtemp())
    a = ap.parse_args()
    name = f"app-{REF}"
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--label", "cs-v4-test=1", "--memory", "128m", "--cpus", "0.25",
                    "python:3.12-slim", "python", "-c", "x=[0]*3_000_000\nwhile True: sum(range(10**6))"], check=True,
                   capture_output=True)
    try:
        inst = os.environ["KOVA_INSTANCE_DIR"]
        app = create_app({"DATABASE": os.path.join(inst, "c.db"), "SECRET_KEY": "e2e", "COOLIFY_URL": "", "COOLIFY_TOKEN": "",
                          "SIM_SPEED": 0.0, "GIT_LOOKUPS": False, "ONE_ACCOUNT_PER_BROWSER": False, "TESTING": True,
                          "METRICS_INGEST_TOKEN": TOKEN})
        conn = connect(app.config["DATABASE"])
        create_user(conn, "sam@example.test", "Sam", PW, "student")
        conn.close()
        c = app.test_client()
        tok = c.get("/api/auth/me").get_json()["csrf"]
        c.post("/api/auth/login", json={"email": "sam@example.test", "password": PW}, headers={"X-CSRF-Token": tok})
        h = {"X-CSRF-Token": c.get("/api/auth/me").get_json()["csrf"]}
        assert c.post("/api/projects", json={"name": "Compute App", "repo_url": "https://github.com/acme/compute-app",
                                             "framework": "react"}, headers=h).status_code == 201
        jobs.drain(app.config["DATABASE"], app.config)
        conn = connect(app.config["DATABASE"])
        conn.execute("UPDATE projects SET provider_ref = ? WHERE slug = 'compute-app'", (REF,))
        conn.commit()
        conn.close()
        server = make_server("127.0.0.1", 0, app, threaded=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        col = collector()
        for i in range(3):                                    # the real collector, three rounds
            print("collector round", i, col.post(base + "/api/internal/metrics", TOKEN, col.sample("cs-v4-test=1", with_disk=i == 0)))
            time.sleep(5)

        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1366, "height": 1100})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/login"); page.fill("#email", "sam@example.test"); page.fill("#password", PW); page.click("#login-btn")
            page.wait_for_url(lambda u: "/login" not in u)
            page.goto(base + "/#/projects/compute-app/compute"); page.wait_for_load_state("networkidle"); page.wait_for_timeout(800)
            text = page.inner_text("body")
            before = page.locator(".card .badge").filter(has_text="Live").first.inner_text()
            page.screenshot(path=os.path.join(a.out, "compute-live.png"), full_page=True)
            print("collector round 4", col.post(base + "/api/internal/metrics", TOKEN, col.sample("cs-v4-test=1")))
            page.wait_for_timeout(16000)                      # the page refreshes itself every 15 s
            after = page.locator(".card .badge").filter(has_text="Live").first.inner_text()
            samples_after = page.inner_text("body")
            browser.close()
        checks = {
            "live badge": "Live" in before,
            "cpu of allocation shown": "of 0.25 CPU allocated" in text,
            "memory of limit shown": "of 128.0 MB" in text,
            "enforced limits shown": "0.25 CPU, 128.0 MB memory" in text,
            "uptime / restarts / health": all(k in text for k in ("Uptime", "Restarts", "Health")),
            "graphs drawn": "Not enough samples yet" not in text,
            "auto refresh added a sample": "4 samples" in samples_after and "3 samples" in text,
            "no page errors": not errors,
        }
        for k, v in checks.items():
            print(("PASS " if v else "FAIL ") + k)
        print("screenshot:", os.path.join(a.out, "compute-live.png"))
        server.shutdown()
        sys.exit(0 if all(checks.values()) else 1)
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


if __name__ == "__main__":
    main()
