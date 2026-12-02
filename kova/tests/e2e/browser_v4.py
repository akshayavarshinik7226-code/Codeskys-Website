"""Real-browser check of the V3/V4 dashboard screens (Playwright driving the installed Chrome).

    python tests/e2e/browser_v4.py [--headed] [--out report.json]

Seeds a throwaway local instance through the API (student, institution staff, admin; a live project,
monitoring data, a form with a file, a team, a cohort with an assignment, a pipeline config), serves it
on 127.0.0.1, then opens every new screen. For each screen it records JavaScript page errors, console
errors, failed API calls (HTTP >= 500, or 4xx on GETs) and whether the expected text is visible; some
screens are also exercised (create a team, validate a pipeline, open the two-step set-up, import a CSV).
It also checks phone width (390 px) for horizontal page scroll. Exit code 1 if anything failed.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ["KOVA_INSTANCE_DIR"] = tempfile.mkdtemp()

import logging  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402
logging.getLogger("werkzeug").setLevel(logging.ERROR)

from kova import create_app, jobs  # noqa: E402
from kova.db import connect, utcnow  # noqa: E402
from kova.users import create_user  # noqa: E402

PW = "Browser-pass-12345!"


def seed():
    inst = os.environ["KOVA_INSTANCE_DIR"]
    app = create_app({"DATABASE": os.path.join(inst, "e.db"), "SECRET_KEY": "e2e", "COOLIFY_URL": "", "COOLIFY_TOKEN": "",
                      "SIM_SPEED": 0.0, "GIT_LOOKUPS": False, "ONE_ACCOUNT_PER_BROWSER": False, "TESTING": True})
    conn = connect(app.config["DATABASE"])
    ids = {n: create_user(conn, f"{n}@example.test", n.title(), PW, role="admin" if n == "admin" else "student")
           for n in ("admin", "sam", "ines", "vic")}
    conn.close()

    def client(who):
        c = app.test_client()
        tok = c.get("/api/auth/me").get_json()["csrf"]
        c.post("/api/auth/login", json={"email": f"{who}@example.test", "password": PW}, headers={"X-CSRF-Token": tok})
        c.h = {"X-CSRF-Token": c.get("/api/auth/me").get_json()["csrf"]}
        return c
    sam, admin, ines = client("sam"), client("admin"), client("ines")
    r = sam.post("/api/projects", json={"name": "Web App", "repo_url": "https://github.com/acme/web-app", "framework": "react"}, headers=sam.h)
    assert r.status_code == 201, r.get_json()
    jobs.drain(app.config["DATABASE"], app.config)
    sam.post("/api/projects/web-app/forms", headers=sam.h, json={"name": "Apply", "fields": [
        {"name": "name", "label": "Name"}, {"name": "cv", "label": "CV", "type": "file", "accept": ["pdf"], "max_mb": 1}]})
    form = sam.get("/api/projects/web-app/forms").get_json()["forms"][0]
    import io
    app.test_client().post(form["endpoint"], data={"name": "Ana", "cv": (io.BytesIO(b"%PDF-1"), "cv.pdf")},
                           content_type="multipart/form-data")
    sam.post("/api/projects/web-app/members", headers=sam.h, json={"email": "vic@example.test", "role": "viewer"})
    vic = client("vic")
    vic.post(f"/api/invites/{vic.get('/api/invites').get_json()['invitations'][0]['id']}/accept", headers=vic.h)
    sam.post("/api/teams", headers=sam.h, json={"name": "Capstone A"})
    sam.put("/api/projects/web-app/pipelines/config", headers=sam.h, json={"yaml": open(ROOT / "docs" / "pipelines" / "frontend.yml").read()})
    conn = connect(app.config["DATABASE"])
    pid = conn.execute("SELECT id FROM projects WHERE slug = 'web-app'").fetchone()[0]
    for i, ok in enumerate((1, 1, 0, 1)):
        conn.execute("INSERT INTO uptime_checks (project_id, ts, ok, status_code, latency_ms) VALUES (?,?,?,?,?)",
                     (pid, f"{utcnow()[:15]}{i}:00+00:00", ok, 200 if ok else 502, 120 + i * 10))
    conn.execute("INSERT INTO component_checks (component, ts, ok, latency_ms) VALUES ('web', ?, 1, 3)", (utcnow(),))
    conn.commit()
    conn.close()
    inst_id = admin.post("/api/institutions", headers=admin.h, json={"name": "City College"}).get_json()["institution"]["id"]
    admin.post(f"/api/institutions/{inst_id}/staff", headers=admin.h, json={"email": "ines@example.test", "role": "admin"})
    cid = ines.post(f"/api/institutions/{inst_id}/cohorts", headers=ines.h, json={"name": "Batch 2026"}).get_json()["cohort"]["id"]
    ines.post(f"/api/cohorts/{cid}/students/import", headers=ines.h, json={"csv": "email\nsam@example.test\n"})
    aid = ines.post(f"/api/cohorts/{cid}/assignments", headers=ines.h, json={"title": "Portfolio", "due_at": "2099-01-01"}).get_json()["assignment"]["id"]
    sam.post(f"/api/assignments/{aid}/submit", headers=sam.h, json={"project": "web-app"})
    admin.post("/api/admin/incidents", headers=admin.h, json={"title": "Slow builds", "body": "Investigating.", "impact": "minor"})
    return app, {"assignment": aid, "cohort": cid}


SCREENS = [
    # (who, hash or path, expected texts, action)
    ("sam", "#/projects/web-app/settings", ["Monitoring", "People & access", "AI assistance", "Managed databases", "Object storage", "Persistent volumes", "Functions"], None),
    ("sam", "#/projects/web-app/pipelines", ["codeskys.yml", "Pipeline secrets", "Runs"], "pipeline"),
    ("sam", "#/projects/web-app/edge", ["Routing and HTTPS", "not a multi-region CDN"], None),
    ("sam", "#/projects/web-app/database", ["Managed databases"], None),
    ("sam", "#/projects/web-app/storage", ["Object storage", "Persistent volumes"], None),
    ("sam", "#/projects/web-app/functions", ["Functions"], None),
    ("sam", "#/projects/web-app/compute", ["Cloud compute", "Resource usage"], None),
    ("sam", "#/projects/web-app/observability", ["Monitoring", "Deployment observability"], None),
    ("sam", "#/projects/web-app/forms", ["Apply"], None),
    ("sam", "#/settings?s=teams", ["Two-step sign-in", "Signed-in browsers", "Teams", "Capstone A"], "team"),
    ("sam", "#/billing", ["Current usage", "Build minutes", "not blocked"], None),
    ("sam", "#/learning", ["My assignments", "Portfolio", "Submitted"], None),
    ("vic", "#/projects/web-app", ["Shared"], None),
    ("ines", "#/learning", ["City College", "Batch 2026", "Import students"], "import"),
    ("ines", "#/learning/assignments/{assignment}", ["Portfolio", "Save review"], None),
    ("admin", "#/platform?t=status", ["Components", "Slow builds", "New incident"], None),
    ("admin", "#/platform?t=ai", ["AI gateway is off", "Providers"], None),
    ("admin", "#/platform?t=system", ["Capacity"], None),
    ("admin", "#/team", ["Team"], "limits"),
]


def run(headed=False):
    from playwright.sync_api import sync_playwright
    app, ctx = seed()
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    results, baseline = [], None
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=not headed)
        pages = {}

        def page_for(who):
            if who in pages:
                return pages[who]
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()
            page.problems = []
            page.on("pageerror", lambda e, p=page: p.problems.append(f"pageerror: {e}"))
            page.on("console", lambda m, p=page: p.problems.append(f"console: {m.text}") if m.type == "error" and "favicon" not in m.text else None)
            page.on("response", lambda r, p=page: p.problems.append(f"HTTP {r.status} {r.request.method} {r.url.replace(base, '')}")
                    if "/api/" in r.url and (r.status >= 500 or (r.status >= 400 and r.request.method == "GET")) else None)
            page.goto(base + "/login")
            page.fill("#email", f"{who}@example.test")
            page.fill("#password", PW)
            page.click("#login-btn")
            page.wait_for_url(lambda u: "/login" not in u, timeout=15000)
            pages[who] = page
            return page

        bp = page_for("sam")
        bp.set_viewport_size({"width": 390, "height": 844})
        bp.goto(base + "/#/projects")
        bp.wait_for_load_state("networkidle")
        baseline = bp.evaluate("document.documentElement.scrollWidth - window.innerWidth")    # pre-existing layout
        bp.set_viewport_size({"width": 1280, "height": 900})
        # Known pre-existing phone overflow (not V4): the settings sub-navigation is one wide row.
        known = {"#/settings?s=teams": "settings sub-navigation row"}
        for who, target, expect, action in SCREENS:
            page = page_for(who)
            page.problems.clear()
            url = base + "/" + target.format(**ctx) if target.startswith("#") else base + target
            page.goto(url)
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(600)
            text = page.inner_text("body")
            missing = [e for e in expect if e not in text]
            note = ""
            try:
                if action == "pipeline":
                    page.fill("textarea", "version: 1\njobs: {}\n")
                    page.get_by_role("button", name="Validate").click()
                    page.wait_for_timeout(500)
                    note = "validate shows error" if "jobs must define" in page.inner_text("body") else "validate: NO ERROR SHOWN"
                elif action == "team":
                    page.get_by_role("button", name="New team").click()
                    page.locator(".modal input").first.fill("Browser Team")
                    page.get_by_role("button", name="Create", exact=True).click()
                    page.wait_for_timeout(800)
                    note = "team created" if "Browser Team" in page.inner_text("body") else "team: NOT CREATED"
                    page.get_by_role("button", name="Set up two-step sign-in").click()
                    page.wait_for_timeout(500)
                    note += "; 2FA modal " + ("shows key" if "authenticator" in page.inner_text("body") else "MISSING")
                    import time as _t
                    from kova.mfa import totp
                    secret = page.locator(".modal .copy span").first.inner_text().strip()
                    page.locator(".modal input").last.fill(totp(secret, int(_t.time() // 30)))
                    page.get_by_role("button", name="Turn on").click()
                    page.wait_for_timeout(1200)
                    note += "; recovery codes " + ("visible" if "Recovery codes" in page.inner_text("body") else "NOT SHOWN")
                    page.keyboard.press("Escape")
                elif action == "import":
                    page.get_by_role("button", name="Import students (CSV)").first.click()
                    page.locator(".modal textarea").fill("name,email\nNew One,new1@example.test\n")
                    page.get_by_role("button", name="Import", exact=True).click()
                    page.wait_for_timeout(1200)
                    note = "import: " + ("temporary password shown" if "new1@example.test" in page.inner_text("body") else "NO RESULT")
                    page.keyboard.press("Escape")
                elif action == "limits":
                    page.locator("tbody tr").nth(1).locator("button").last.click()
                    page.get_by_text("Plan limits & usage").click()
                    page.wait_for_timeout(600)
                    note = "limits modal " + ("open" if "Build minutes per 30 days" in page.inner_text("body") else "MISSING")
                    page.keyboard.press("Escape")
            except Exception as exc:  # noqa: BLE001
                note = f"action failed: {exc.__class__.__name__}: {str(exc)[:160]}"
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            page.set_viewport_size({"width": 1280, "height": 900})
            results.append({"who": who, "screen": target, "missing": missing, "problems": list(dict.fromkeys(page.problems)),
                            "action": note, "phone_overflow_px": overflow, "baseline_overflow_px": baseline,
                            "known_overflow": known.get(target)})
        # public status page
        page = browser.new_page()
        page.goto(base + "/status")
        results.append({"who": "public", "screen": "/status", "missing": [e for e in ("status", "Components") if e not in page.inner_text("body")],
                        "problems": [], "action": "", "phone_overflow_px": 0, "baseline_overflow_px": 0})
        browser.close()
    server.shutdown()
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args()
    results = run(a.headed)
    bad = 0
    for r in results:
        failed = r["missing"] or r["problems"] or "MISSING" in r["action"] or "NOT" in r["action"] or "failed" in r["action"] \
            or "NO " in r["action"] or (r["phone_overflow_px"] > r["baseline_overflow_px"] + 2 and not r.get("known_overflow"))
        bad += bool(failed)
        print(("FAIL " if failed else "ok   ") + f"{r['who']:6} {r['screen']:42} {r['action']}"
              + (f" missing={r['missing']}" if r["missing"] else "") + (f" problems={r['problems']}" if r["problems"] else "")
              + (f" phone-overflow={r['phone_overflow_px']}px (baseline {r['baseline_overflow_px']})" if r["phone_overflow_px"] > 2 else ""))
    if a.out:
        Path(a.out).write_text(json.dumps(results, indent=2))
    print(f"{len(results) - bad}/{len(results)} screens passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
