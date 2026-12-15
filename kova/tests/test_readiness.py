"""Pre-deployment readiness (kova.readiness) and documentation hosting (kova.docsite).

An upload is classified before anything is deployed: a document-only archive (FlowForge_project.zip
held one Markdown specification) is refused with what it contains and what is missing, never sent
to the static publisher or a build slot, and never reported as deployed."""
import io
import json
import os
import tempfile
import zipfile
from pathlib import Path

from kova import docsite, readiness
from kova.db import connect
from kova.uploads import human_size
from .base import AppTestCase, STUDENT
from .test_uploads import make_zip

CFG = {"MAX_UPLOAD_MB": 100, "MAX_UPLOAD_FILES": 20000}
FASTAPI = "from fastapi import FastAPI\napp = FastAPI()\n"
FLOWFORGE_SPEC = ("# FlowForge — owner-only architecture and project specification\n\n"
                  "Confidential. FastAPI backend, HTML dashboard, workflow engine, SQLite or PostgreSQL.\n")


def vite_pkg():
    return json.dumps({"scripts": {"dev": "vite", "build": "vite build"}, "dependencies": {"react": "18.3.1"},
                       "devDependencies": {"vite": "5.4.0"}})


class ReadinessCase:
    def check(self, files, builds=True, root_dir="", raw=None):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "upload.zip"
        if raw is not None:
            path.write_bytes(raw)
        else:
            path.write_bytes(make_zip(files).getvalue())
        return readiness.check(path, CFG | {"INSTANCE_DIR": str(tmp)}, root_dir=root_dir, builds=builds,
                               queue_depth=0)


class ClassificationTests(ReadinessCase, AppTestCase):
    # ---- nothing to run: identified before deploying, with what is there and what is missing
    def test_markdown_only_zip_is_documentation_and_not_deployable(self):
        r = self.check({"FlowForge_project.md": FLOWFORGE_SPEC})
        self.assertEqual((r["kind"], r["ready"], r["deploy_as"]), ("documentation", False, None))
        self.assertEqual([f["path"] for f in r["files"]], ["FlowForge_project.md"])
        self.assertNotIn("no web application to run", r["summary"].lower())
        self.assertNotIn("no web application to run", r["missing"].lower())
        self.assertIn("No executable application source files", r["missing"])
        self.assertEqual(r["options"], ["replace", "docs"])
        self.assertEqual(r["confidential"], ["FlowForge_project.md"])
        self.assertNotIn("0.0 MB", r["size"])
        self.assertTrue(r["size"].endswith(" B"))

    def test_pdf_only_zip_is_documentation(self):
        r = self.check({"report.pdf": "%PDF-1.7", "slides.pdf": "%PDF-1.7"})
        self.assertEqual((r["kind"], r["ready"]), ("documentation", False))
        self.assertIn("docs", r["options"])

    def test_dataset_only_zip_is_a_dataset(self):
        r = self.check({"data/train.csv": "a,b\n1,2\n", "data/test.parquet": "PAR1"})
        self.assertEqual((r["kind"], r["ready"]), ("dataset", False))
        self.assertEqual(r["options"], ["replace", "docs"])  # train.csv can be published as a dataset site
        self.assertEqual(r["counts"], {"data": 2})

    def test_dataset_with_readme_is_never_auto_published_as_a_preview(self):
        r = self.check({"data/x.csv": "a\n1\n", "README.md": "# Data"})
        self.assertEqual((r["kind"], r["ready"]), ("dataset", False))
        self.assertIn("docs", r["options"])

    def test_many_documents_next_to_an_app_do_not_make_it_documentation(self):
        files = {f"docs/spec-{i}.pdf": "%PDF" for i in range(30)} | {f"notes/{i}.md": "x" for i in range(30)}
        r = self.check(files | {"main.py": FASTAPI, "requirements.txt": "fastapi\n"})
        self.assertEqual((r["kind"], r["ready"], r["framework"]), ("application", True, "fastapi"))

    def test_notebooks_scripts_unsupported_and_unsafe(self):
        self.assertEqual(self.check({"a.ipynb": "{}", "d.csv": "x"})["kind"], "notebooks")
        self.assertEqual(self.check({"train.py": "print(1)"})["kind"], "job")    # executable: kova.pyjobs runs it
        self.assertEqual(self.check({"lib/util.py": "def f():\n    return 1\n"})["kind"], "scripts")
        go = self.check({"go.mod": "module x", "main.go": "package main"})
        self.assertEqual((go["kind"], go["problems"][0]["origin"]), ("unsupported", "unsupported"))
        lab = self.check({"package.json": json.dumps({"name": "juice-shop"}), "app.js": "x"})
        self.assertEqual(lab["kind"], "unsafe")

    # ---- websites
    def test_single_html_file(self):
        r = self.check({"index.html": "<h1>Hi</h1>"})
        self.assertEqual((r["kind"], r["ready"], r["deploy_as"]), ("static", True, "static"))

    def test_nested_static_website(self):
        r = self.check({"project/site/index.html": "x", "project/site/css/a.css": "y"})
        self.assertEqual((r["kind"], r["ready"]), ("static", True))
        r = self.check({"project/dist/index.html": "x", "project/README.md": "y"})
        self.assertEqual((r["kind"], r["root_dir"]), ("static", "dist"))

    # ---- applications: framework, root, start command from the real files
    def test_nested_fastapi_application(self):
        r = self.check({"project/backend/main.py": FASTAPI, "project/backend/requirements.txt": "fastapi\n",
                        "project/README.md": "x"})
        self.assertEqual((r["kind"], r["ready"], r["framework"], r["root_dir"]), ("application", True, "fastapi", "backend"))
        self.assertEqual(r["settings"]["start"], "uvicorn main:app --host 0.0.0.0 --port 8000")

    def test_fastapi_app_object_in_a_package_is_not_hardcoded_main_app(self):
        r = self.check({"app/__init__.py": "", "app/main.py": "from fastapi import FastAPI\napi = FastAPI()\n",
                        "requirements.txt": "fastapi\n"})
        self.assertIn("uvicorn app.main:api", r["settings"]["start"])

    def test_fastapi_with_sqlite_postgres_and_dashboard(self):
        pg = self.check({"main.py": FASTAPI + "import psycopg2\n", "requirements.txt": "fastapi\npsycopg2-binary\n"})
        self.assertIn("postgresql", pg["services"])
        lite = self.check({"main.py": "import sqlite3\n" + FASTAPI + "db = sqlite3.connect('data.db')\n",
                           "requirements.txt": "fastapi\n"})
        self.assertEqual((lite["kind"], lite["ready"]), ("application", True))
        dash = self.check({"main.py": FASTAPI, "requirements.txt": "fastapi\n", "static/index.html": "<h1>x</h1>"})
        self.assertEqual((dash["framework"], dash["warnings"]), ("fastapi", []))   # static/ is part of the app

    def test_python_frameworks(self):
        cases = {"flask": ({"app.py": "from flask import Flask\napp = Flask(__name__)\n", "requirements.txt": "flask\n"},
                           "gunicorn app:app"),
                 "django": ({"manage.py": "x", "mysite/settings.py": "x", "mysite/wsgi.py": "x",
                             "requirements.txt": "django\n"}, "gunicorn mysite.wsgi"),
                 "streamlit": ({"app.py": "import streamlit as st\n", "requirements.txt": "streamlit\n"},
                               "streamlit run app.py"),
                 "gradio": ({"app.py": "import gradio as gr\n", "requirements.txt": "gradio\n"}, "python app.py")}
        for fw, (files, start) in cases.items():
            with self.subTest(fw):
                r = self.check(files)
                self.assertEqual((r["kind"], r["framework"], r["ready"]), ("application", fw, True))
                self.assertIn(start, r["settings"]["start"])
                self.assertTrue(r["settings"]["runtime"].startswith("Python 3."))

    def test_node_react_and_dockerfile(self):
        react = self.check({"package.json": vite_pkg(), "index.html": "<div id=root>", "src/main.jsx": "x"})
        self.assertEqual((react["framework"], react["ready"]), ("react", True))
        node = self.check({"package.json": json.dumps({"scripts": {"start": "node server.js"},
                                                       "dependencies": {"express": "4"}}), "server.js": "x"})
        self.assertEqual((node["framework"], node["settings"]["start"]), ("node", "npm start"))
        docker = self.check({"Dockerfile": "FROM python:3.12-slim\nEXPOSE 5000\nCMD python app.py\n", "app.py": "x"})
        self.assertEqual((docker["framework"], docker["settings"]["port"]), ("docker", 5000))

    def test_monorepo_offers_the_application_roots(self):
        files = {"frontend/package.json": vite_pkg(), "frontend/index.html": "x",
                 "backend/main.py": FASTAPI, "backend/requirements.txt": "fastapi\n"}
        r = self.check(files)
        roots = sorted(c["root"] for c in r["candidates"] if c["deployable"])
        self.assertEqual(roots, ["backend", "frontend"])
        self.assertTrue(any("Several applications" in w for w in r["warnings"]))
        chosen = self.check(files, root_dir="frontend")
        self.assertEqual((chosen["framework"], chosen["root_dir"], chosen["warnings"]), ("react", "frontend", []))

    def test_multi_service_compose(self):
        r = self.check({"docker-compose.yml": "services:\n  web:\n    build: .\n    ports: ['8000:8000']\n"
                                              "  db:\n    image: postgres:16\n",
                        "Dockerfile": "FROM python:3.12-slim\nEXPOSE 8000\n", "app.py": "x"})
        self.assertEqual((r["kind"], r["framework"]), ("application", "compose"))

    def test_invalid_entry_point_is_reported_before_deploying(self):
        r = self.check({"main2.py": "x", "requirements.txt": "flask\n"})
        self.assertTrue(r["warnings"] or not r["ready"], r)

    def test_uploads_without_a_build_server_say_so(self):
        r = self.check({"main.py": FASTAPI, "requirements.txt": "fastapi\n"}, builds=False)
        self.assertEqual((r["kind"], r["ready"], r["problems"][0]["origin"]), ("application", False, "unsupported"))

    # ---- archive safety
    def test_invalid_and_unsafe_archives(self):
        self.assertEqual(self.check({}, raw=b"not a zip")["kind"], "invalid")
        trav = self.check({"index.html": "x", "../evil.txt": "y"})
        self.assertEqual((trav["kind"], trav["ready"]), ("invalid", False))
        self.assertIn("outside", trav["summary"])
        absolute = self.check({"/etc/passwd": "x"})
        self.assertIn("absolute", absolute["summary"])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("bomb.txt", b"0" * (101 * 1024 * 1024))       # 101 MB that compresses to ~100 KB
        bomb = self.check({}, raw=buf.getvalue())
        self.assertEqual(bomb["kind"], "invalid")
        self.assertIn("once unpacked", bomb["summary"])

    def test_ignored_folders_do_not_count(self):
        r = self.check({"index.html": "x", "node_modules/a/b.js": "x", "__pycache__/m.pyc": "x",
                        ".venv/bin/python": "x", "__MACOSX/._index.html": "x", ".DS_Store": "x"})
        self.assertEqual((r["kind"], r["file_count"]), ("static", 1))

    def test_a_zip_inside_a_zip_is_unwrapped_once(self):
        tmp = Path(tempfile.mkdtemp())
        outer = tmp / "outer.zip"
        outer.write_bytes(make_zip({"project.zip": make_zip({"index.html": "x"}).getvalue()}).getvalue())
        inner = readiness.unwrap_nested(outer, 10 * 1024 * 1024)
        self.assertIsNotNone(inner)
        self.assertEqual(zipfile.ZipFile(inner).namelist(), ["index.html"])
        two = tmp / "two.zip"
        two.write_bytes(make_zip({"a.zip": b"x", "b.zip": b"y"}).getvalue())
        self.assertIsNone(readiness.unwrap_nested(two, 10 * 1024 * 1024))

    def test_sizes_are_never_rounded_to_zero(self):
        self.assertEqual(human_size(194), "194 B")
        self.assertEqual(human_size(1536), "1.5 KB")
        self.assertEqual(human_size(50_000_000), "47.7 MB")


class DocsiteTests(AppTestCase):
    def test_markdown_cannot_inject_script(self):
        out = docsite.markdown_to_html("# T\n<script>alert(1)</script>\n[x](javascript:alert(1)) "
                                       "<img src=x onerror=alert(1)> [ok](https://example.com) **b** `c<d>`")
        self.assertNotIn("<script", out)
        self.assertNotIn("<img", out)
        self.assertNotIn("javascript:", out)
        self.assertIn('<a href="https://example.com"', out)
        self.assertIn("<strong>b</strong>", out)
        self.assertIn("<code>c&lt;d&gt;</code>", out)

    def test_markdown_structure(self):
        out = docsite.markdown_to_html("## H\n\n- a\n- b\n\n1. x\n\n```py\n<b>\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n")
        for part in ("<h2>H</h2>", "<ul><li>a</li><li>b</li></ul>", "<ol><li>x</li></ol>",
                     "<pre><code>&lt;b&gt;</code></pre>", "<td>1</td>"):
            self.assertIn(part, out)

    def test_notebook_outputs_are_text_or_images_only(self):
        nb = json.dumps({"cells": [
            {"cell_type": "markdown", "source": ["# Analysis"]},
            {"cell_type": "code", "source": "print(1)", "outputs": [
                {"output_type": "stream", "text": ["1\n"]},
                {"output_type": "display_data", "data": {"text/html": "<script>x()</script>", "text/plain": "obj"}},
                {"output_type": "display_data", "data": {"application/javascript": "x()"}}]}]})
        out = docsite.notebook_to_html(nb)
        self.assertIn("<h1>Analysis</h1>", out)
        self.assertNotIn("<script", out)
        self.assertIn("obj", out)

    def test_site_has_a_no_script_policy_and_lists_every_document(self):
        built = docsite.build({"README.md": b"# Hello", "guide.md": b"See [readme](README.md)",
                               "spec.pdf": b"%PDF", "slides.pptx": b"PK"}, "Demo")
        site = built["site"]
        self.assertIn("index.html", site)
        self.assertIn(b"default-src 'none'", site["index.html"])
        self.assertIn(b"<h1>Hello</h1>", site["index.html"])
        self.assertIn("files/spec.pdf", site)
        self.assertEqual(built["skipped"], ["slides.pptx"])
        self.assertIn(b'href="README.html"', site["docs/guide.html"])


class UploadReadinessApiTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.login(STUDENT[0], STUDENT[2])

    def send(self, path, form):
        return self.client.post(path, data=form, content_type="multipart/form-data",
                                headers={"X-CSRF-Token": self.csrf()})

    def counts(self):
        conn = connect(self.app.config["DATABASE"])
        try:
            return (conn.execute("SELECT COUNT(*) FROM projects WHERE source_type = 'upload'").fetchone()[0],
                    conn.execute("SELECT COUNT(*) FROM deployments").fetchone()[0])
        finally:
            conn.close()

    def drain(self):
        from kova import jobs
        return jobs.drain(self.app.config["DATABASE"], self.app.config)

    def flowforge(self):
        return make_zip({"FlowForge_project.md": FLOWFORGE_SPEC})

    def test_flowforge_document_zip_is_refused_before_any_deployment(self):
        r = self.send("/api/projects/upload", {"name": "FlowForge", "file": (self.flowforge(), "FlowForge_project.zip")})
        self.assertEqual(r.status_code, 422)
        body = r.get_json()
        self.assertEqual(body["readiness"]["kind"], "documentation")
        self.assertIn("documentation only", body["error"])
        self.assertTrue(body["check_token"])
        self.assertEqual(self.counts(), (0, 0))         # no project, no static deployment, no build

    def test_check_then_deploy_without_sending_the_files_again(self):
        r = self.send("/api/projects/upload/check", {"file": (make_zip({"index.html": "<h1>ok</h1>"}), "s.zip")})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertTrue(r.get_json()["readiness"]["ready"])
        self.assertEqual(self.counts(), (0, 0))
        token = r.get_json()["check_token"]
        r2 = self.send("/api/projects/upload", {"name": "Checked", "check_token": token})
        self.assertEqual(r2.status_code, 201, r2.get_json())
        self.drain()
        slug = r2.get_json()["project"]["slug"]
        self.assertIn(b"<h1>ok</h1>", self.client.get(f"/live/{slug}/").data)
        incoming = Path(self.app.config["INSTANCE_DIR"]) / "uploads" / "_incoming"
        self.assertEqual([f for f in incoming.iterdir() if f.stem == token], [])   # a checked upload is used once
        again = self.send(f"/api/projects/{slug}/upload", {"check_token": token})
        self.assertEqual(again.status_code, 422)
        self.assertIn("expired", again.get_json()["error"])

    def test_a_check_token_belongs_to_its_owner(self):
        token = self.send("/api/projects/upload/check",
                          {"file": (make_zip({"index.html": "x"}), "s.zip")}).get_json()["check_token"]
        other = self.app.test_client()
        conn = connect(self.app.config["DATABASE"])
        from kova.users import create_user
        create_user(conn, "o2@example.test", "Other", "other-pass-123456", role="student")
        conn.close()
        self.login("o2@example.test", "other-pass-123456", client=other)
        r = other.post("/api/projects/upload", data={"name": "Steal", "check_token": token},
                       content_type="multipart/form-data", headers={"X-CSRF-Token": self.csrf(other)})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(other.get(f"/api/projects/upload/check/{token}/docs/").status_code, 404)
        self.assertEqual(self.client.get("/api/projects/upload/check/../../x/docs/").status_code, 404)

    def test_documentation_hosting_needs_preview_and_explicit_confirmation(self):
        token = self.send("/api/projects/upload/check",
                          {"file": (self.flowforge(), "FlowForge_project.zip")}).get_json()["check_token"]
        preview = self.client.get(f"/api/projects/upload/check/{token}/docs/")
        self.assertEqual(preview.status_code, 200)
        self.assertIn("sandbox", preview.headers["Content-Security-Policy"])
        self.assertIn(b"FlowForge", preview.data)
        self.assertEqual(self.counts(), (0, 0))
        r = self.send("/api/projects/upload", {"name": "FF docs", "check_token": token, "mode": "docs"})
        self.assertEqual(r.status_code, 422)                       # not confirmed
        r = self.send("/api/projects/upload", {"name": "FF docs", "check_token": token, "mode": "docs",
                                               "confirm_public": "1"})
        self.assertEqual(r.status_code, 422)                       # marked confidential: needs its own confirmation
        self.assertIn("confidential", r.get_json()["error"])
        self.assertEqual(self.counts(), (0, 0))
        r = self.send("/api/projects/upload", {"name": "FF docs", "check_token": token, "mode": "docs",
                                               "confirm_public": "1", "confirm_confidential": "1"})
        self.assertEqual(r.status_code, 201, r.get_json())
        self.drain()
        slug = r.get_json()["project"]["slug"]
        page = self.client.get(f"/live/{slug}/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"owner-only architecture", page.data)
        self.assertNotIn(b"<script", page.data)

    def test_an_app_cannot_be_published_as_documentation(self):
        token = self.send("/api/projects/upload/check",
                          {"file": (make_zip({"index.html": "x", "README.md": "y"}), "s.zip")}).get_json()["check_token"]
        r = self.send("/api/projects/upload", {"name": "N", "check_token": token, "mode": "docs", "confirm_public": "1"})
        self.assertEqual(r.status_code, 422)

    def test_a_document_reupload_leaves_the_live_site_alone(self):
        r = self.send("/api/projects/upload", {"name": "Live", "file": (make_zip({"index.html": "v1"}), "s.zip")})
        self.drain()
        slug = r.get_json()["project"]["slug"]
        r2 = self.send(f"/api/projects/{slug}/upload", {"file": (self.flowforge(), "FlowForge_project.zip")})
        self.assertEqual(r2.status_code, 422)
        self.assertEqual(self.counts(), (1, 1))
        self.assertIn(b"v1", self.client.get(f"/live/{slug}/").data)

    def test_bad_root_directory_is_refused(self):
        r = self.send("/api/projects/upload/check", {"file": (make_zip({"index.html": "x"}), "s.zip"),
                                                     "root_dir": "../etc"})
        self.assertEqual(r.status_code, 422)

    def test_incoming_uploads_are_swept(self):
        self.send("/api/projects/upload/check", {"file": (make_zip({"index.html": "x"}), "s.zip")})
        incoming = Path(self.app.config["INSTANCE_DIR"]) / "uploads" / "_incoming"
        old = 1_000_000_000
        for f in incoming.iterdir():
            os.utime(f, (old, old))
        from kova.uploads import sweep_files
        conn = connect(self.app.config["DATABASE"])
        try:
            sweep_files(conn, self.app.config)
        finally:
            conn.close()
        self.assertEqual(list(incoming.iterdir()), [])
