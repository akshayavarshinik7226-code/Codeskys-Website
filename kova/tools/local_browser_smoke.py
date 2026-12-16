"""Browser smoke test for the running local Codeskys instance.

Uses only the isolated local accounts and creates one temporary static ZIP project.
The project is served by Codeskys' real upload/static-host path; no Docker or external
provider is required for this test.
"""
from __future__ import annotations

import io
import json
import sys
import time
import zipfile
from pathlib import Path

from playwright.sync_api import sync_playwright


BASE = "http://127.0.0.1:5000"
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "artifacts-local"
ADMIN = ("admin.local@codeskys.dev", "CodeskysLocalAdmin!2026")
STUDENT = ("candidate.local@codeskys.dev", "CodeskysLocalStudent!2026")


def zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.html", "<!doctype html><title>Codeskys local verification</title>"
                    "<h1>Real local upload result</h1><p id='result'>static upload passed</p>")
        zf.writestr("assets/app.js", "document.body.dataset.codeskys='verified';")
    return buf.getvalue()


def login(page, account):
    page.goto(BASE + "/login", wait_until="networkidle")
    page.fill("#email", account[0])
    page.fill("#password", account[1])
    page.click("#login-btn")
    page.wait_for_url(lambda url: "/login" not in url, timeout=15000)


def main() -> int:
    OUT.mkdir(exist_ok=True)
    report = {"screenshots": [], "upload": {}, "errors": []}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 960})
        page = context.new_page()
        page.on("pageerror", lambda exc: report["errors"].append("pageerror: " + str(exc)))
        page.on("console", lambda msg: report["errors"].append("console: " + msg.text)
                if msg.type == "error" and "favicon" not in msg.text else None)

        login(page, ADMIN)
        for name, url in (("admin-dashboard", BASE + "/#/platform?t=status"),
                          ("admin-team", BASE + "/#/team"),
                          ("admin-projects", BASE + "/#/projects")):
            page.goto(url, wait_until="networkidle")
            page.screenshot(path=str(OUT / (name + ".png")), full_page=True)
            report["screenshots"].append(name + ".png")

        me = page.request.get(BASE + "/api/auth/me").json()
        csrf = me["csrf"]
        slug = "local-verified-" + str(int(time.time()))
        response = page.request.post(
            BASE + "/api/projects/upload",
            headers={"X-CSRF-Token": csrf},
            multipart={"name": "Local Verified Upload", "slug": slug,
                       "file": {"name": "local-verified.zip", "mimeType": "application/zip",
                                "buffer": zip_bytes()}},
        )
        body = response.json()
        report["upload"]["status_code"] = response.status
        report["upload"]["response"] = body
        if response.status != 201:
            raise RuntimeError(json.dumps(body))
        dep_id = body["deployment_id"]
        for _ in range(30):
            state = page.request.get(BASE + f"/api/deployments/{dep_id}").json()["deployment"]
            if state["status"] not in ("queued", "building"):
                break
            time.sleep(0.25)
        report["upload"]["deployment"] = state
        live = page.request.get(BASE + f"/live/{slug}/")
        report["upload"]["live_status"] = live.status
        report["upload"]["live_contains_marker"] = "Real local upload result" in live.text()
        page.goto(BASE + f"/#/projects/{slug}", wait_until="networkidle")
        page.screenshot(path=str(OUT / "student-project-result.png"), full_page=True)
        report["screenshots"].append("student-project-result.png")

        context.clear_cookies()
        page = context.new_page()
        login(page, STUDENT)
        page.goto(BASE + "/#/projects", wait_until="networkidle")
        page.screenshot(path=str(OUT / "candidate-dashboard.png"), full_page=True)
        report["screenshots"].append("candidate-dashboard.png")
        browser.close()

    (OUT / "local-browser-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["upload"].get("live_status") == 200 and report["upload"].get("live_contains_marker") else 1


if __name__ == "__main__":
    raise SystemExit(main())
