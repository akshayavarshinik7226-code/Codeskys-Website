"""Application detection in uploads that used to be refused with "This project has no web application to run".

Found with real uploads (15 Dec 2026):

* ORBITOPS ("Devops project all files.zip") is a bundle: four ZIPs (master solution, candidate kit, hub, dataset)
  and two documents. Only a ZIP holding exactly one ZIP was looked into, and an inner ``.zip`` counted as source
  code, so a complete FastAPI application was refused as "scripts".
* orbitops-master's docker-compose.yml is a local development stack (API + Prometheus + Grafana + OTel). Codeskys
  cannot run those images, but the upload was reported ready as a compose application and would only have failed
  in the build; the API in backend/ (its own Dockerfile) is the application.
* A web app in a folder without requirements.txt (src/main.py with FastAPI), or more than two folders down, was
  run as a batch *job*: the job would have "succeeded" without ever serving the app.
* A Streamlit page that is not at the top (ui/Home.py) got the preset's "streamlit run app.py", a missing file.
* Data with documents and an offline HTML viewer was refused as "scripts" (.html counted as code), and data-only
  uploads had no alternative at all.
"""
import io
import json
import tempfile
import zipfile
from pathlib import Path

from kova import docsite, projectscan, readiness
from .base import AppTestCase, STUDENT
from .test_uploads import make_zip

CFG = {"MAX_UPLOAD_MB": 100, "MAX_UPLOAD_FILES": 20000}
FASTAPI = "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/health')\ndef health():\n    return {'ok': True}\n"
FLASK = "from flask import Flask\napp = Flask(__name__)\n"
STREAMLIT = "import streamlit as st\nst.title('Dashboard')\n"
BACKEND_DOCKERFILE = ("FROM python:3.12-slim\nWORKDIR /app\nCOPY requirements.txt .\nRUN pip install -r requirements.txt\n"
                      "COPY app ./app\nEXPOSE 8000\nCMD [\"uvicorn\", \"app.main:app\", \"--host\", \"0.0.0.0\", \"--port\", \"8000\"]\n")
DEV_STACK = ("services:\n  api:\n    build: ./backend\n    ports: [\"8000:8000\"]\n"
             "  prometheus:\n    image: prom/prometheus:v2.55.1\n    ports: [\"9090:9090\"]\n"
             "  grafana:\n    image: grafana/grafana:11.3.0\n    ports: [\"3000:3000\"]\n")


def zbytes(files: dict) -> bytes:
    return make_zip(files).getvalue()


def orbitops_master() -> dict:
    files = {"orbitops-master/docker-compose.yml": DEV_STACK, "orbitops-master/README.md": "# ORBITOPS\n",
             "orbitops-master/.env.example": "HUB_URL=\n",
             "orbitops-master/backend/Dockerfile": BACKEND_DOCKERFILE,
             "orbitops-master/backend/requirements.txt": "fastapi\nuvicorn[standard]\n",
             "orbitops-master/backend/app/__init__.py": "", "orbitops-master/backend/app/main.py": FASTAPI,
             "orbitops-master/frontend/package.json": json.dumps({"scripts": {"build": "vite build"},
                                                                  "devDependencies": {"vite": "5.4.11"}}),
             "orbitops-master/frontend/index.html": "<div id=root></div>"}
    files |= {f"orbitops-master/data/reference/tables/t{i}.csv": "a,b\n1,2\n" for i in range(6)}
    return files


def orbitops_bundle() -> dict:
    return {"orbitops-master.zip": zbytes(orbitops_master()),
            "orbitops-candidate-kit.zip": zbytes({"orbitops/backend/requirements.txt": "fastapi\n",
                                                  "orbitops/backend/app/main.py": FASTAPI}),
            "orbitops-reference-dataset.zip": zbytes({"pack/tables/a.csv": "a\n1\n", "pack/library.html": "<p>x</p>",
                                                      "pack/data_dictionary.md": "# Dictionary"}),
            "OWNER_GUIDE.md": "# Owner guide (private)\n", "HCC_Document_Library.html": "<html>library</html>",
            "Archives changed.txt": "notes"}


class Check:
    def path(self, files: dict) -> Path:
        tmp = Path(tempfile.mkdtemp())
        p = tmp / "upload.zip"
        p.write_bytes(zbytes(files))
        self.cfg = CFG | {"INSTANCE_DIR": str(tmp)}
        return p

    def check(self, files: dict, builds=True):
        p = self.path(files)
        return readiness.check(p, self.cfg, builds=builds, queue_depth=0)


class BundleTests(Check, AppTestCase):
    def test_the_bundle_deploys_the_archive_that_holds_the_application(self):
        outer = self.path(orbitops_bundle())
        picked = readiness.pick_bundled(outer, self.cfg, builds=True)
        self.assertIsNotNone(picked)
        self.assertEqual(picked["used"], "orbitops-master.zip", "the most complete application wins")
        others = {o["name"]: o["kind"] for o in picked["others"]}
        self.assertEqual(others["orbitops-candidate-kit.zip"], "application")
        self.assertEqual(others["orbitops-reference-dataset.zip"], "dataset")
        r = readiness.check(picked["path"], self.cfg, builds=True, queue_depth=0)
        self.assertTrue(r["ready"], r)
        self.assertEqual((r["framework"], r["root_dir"]), ("docker", "backend"))
        # Nothing but the chosen archive is left on disk.
        self.assertEqual(sorted(p.name for p in outer.parent.iterdir()), sorted({outer.name, picked["path"].name}))

    def test_a_bundle_is_left_alone_when_the_upload_itself_is_the_project(self):
        files = {"index.html": "<h1>site</h1>", "assets.zip": zbytes({"index.html": "other"})}
        self.assertIsNone(readiness.pick_bundled(self.path(files), self.cfg, builds=True))

    def test_a_bundle_without_any_application_is_not_unwrapped(self):
        files = {"a.zip": zbytes({"x.csv": "a\n1\n"}), "b.zip": zbytes({"notes.md": "# n"}), "README.md": "# r"}
        self.assertIsNone(readiness.pick_bundled(self.path(files), self.cfg, builds=True))

    def test_a_damaged_inner_archive_is_skipped(self):
        files = {"broken.zip": b"PK\x03\x04 not really", "site.zip": zbytes({"index.html": "<h1>ok</h1>"}),
                 "guide.md": "# g"}
        picked = readiness.pick_bundled(self.path(files), self.cfg, builds=True)
        self.assertEqual(picked["used"], "site.zip")

    def test_archives_and_web_pages_are_not_source_code(self):
        self.assertEqual(readiness.file_kind("bundle/orbitops-master.zip"), "archive")
        self.assertEqual(readiness.file_kind("HCC_Document_Library.html"), "page")
        self.assertEqual(readiness.file_kind("src/app.py"), "code")


class ApplicationRootTests(Check, AppTestCase):
    def test_an_unusable_compose_file_falls_back_to_the_application_it_builds(self):
        r = self.check(orbitops_master())
        self.assertTrue(r["ready"], r)
        self.assertEqual((r["kind"], r["framework"], r["root_dir"]), ("application", "docker", "backend"))
        self.assertTrue(any("docker-compose.yml" in w and "prom/prometheus" in w for w in r["warnings"]), r["warnings"])

    def test_a_usable_compose_file_is_still_deployed_as_compose(self):
        files = {"docker-compose.yml": "services:\n  web:\n    build: ./web\n    ports: [\"8000:8000\"]\n"
                                       "  db:\n    image: postgres:16\n",
                 "web/Dockerfile": BACKEND_DOCKERFILE, "web/app/main.py": FASTAPI}
        self.assertEqual(projectscan.detect(set(files), files.get), ("compose", ""))

    def test_an_unusable_compose_file_with_nothing_else_keeps_its_own_explanation(self):
        files = {"docker-compose.yml": "services:\n  a:\n    image: grafana/grafana:11\n  b:\n    image: prom/prometheus:v2\n"}
        verdict = projectscan.classify(set(files), files.get)
        self.assertEqual(verdict["category"], "configure")
        self.assertIn("grafana", verdict["detail"])

    def test_web_apps_without_requirements_in_a_folder_are_applications_not_jobs(self):
        for files, fw, root in (({"src/main.py": FASTAPI, "README.md": "# x"}, "fastapi", "src"),
                                ({"src/app.py": FLASK, "data/x.csv": "a\n1\n"}, "flask", "src"),
                                ({"projects/demo/web/app.py": STREAMLIT, "projects/demo/web/requirements.txt": "streamlit\n",
                                  "docs/a.md": "x"}, "streamlit", "projects/demo/web"),
                                ({"a/b/c/d/app.py": STREAMLIT, "a/b/c/d/requirements.txt": "streamlit\n",
                                  "README.md": "# r"},
                                 "streamlit", "a/b/c/d")):
            with self.subTest(root):
                r = self.check(files)
                self.assertTrue(r["ready"], r)
                self.assertEqual((r["kind"], r["framework"], r["root_dir"]), ("application", fw, root))
                self.assertNotEqual(r["deploy_as"], "job")

    def test_a_web_app_is_not_offered_as_a_job_when_builds_are_off(self):
        r = self.check({"src/main.py": FASTAPI}, builds=False)
        self.assertNotEqual(r["kind"], "job")
        self.assertEqual(r["kind"], "application")

    def test_the_streamlit_page_that_exists_is_the_one_started(self):
        r = self.check({"requirements.txt": "streamlit\npandas\n", "ui/Home.py": STREAMLIT, "data/x.csv": "a\n1\n"})
        self.assertTrue(r["ready"], r)
        self.assertIn("streamlit run ui/Home.py", r["settings"]["start"])

    def test_tests_and_examples_are_never_the_application(self):
        files = {"tests/app.py": FLASK, "examples/demo/app.py": STREAMLIT, "tool.py": "print('hi')\n"}
        r = self.check(files)
        self.assertNotEqual(r["kind"], "application")

    def test_scripts_with_data_still_run_as_a_job(self):
        r = self.check({"analysis.py": "import csv\nprint(open('data.csv').read())\n", "data.csv": "a\n1\n"})
        self.assertEqual((r["kind"], r["deploy_as"]), ("job", "job"))


class NoApplicationTests(Check, AppTestCase):
    def test_data_documents_and_an_html_viewer_offer_a_dataset_site(self):
        r = self.check({"library.html": "<html>x</html>", "tables/x.csv": "a,b\n1,2\n", "dictionary.md": "# d"})
        self.assertEqual(r["kind"], "dataset")
        self.assertIn("docs", r["options"])

    def test_data_only_uploads_offer_a_dataset_site(self):
        r = self.check({"chats.json": json.dumps([{"a": 1}]), "tables/sales.csv": "region,total\nN,3\n"})
        self.assertEqual(r["kind"], "dataset")
        self.assertIn("docs", r["options"])

    def test_the_refusal_no_longer_sends_the_student_to_the_root_directory_setting(self):
        msg = projectscan.refusal({"main.tf", "vars.tf"})
        self.assertIn("no web application", msg)
        self.assertNotIn("set the Root directory", msg)
        self.assertIn("every folder", msg)

    def test_csv_and_json_are_rendered_safely_as_tables(self):
        built = docsite.build({"data/sales.csv": b"region,<b>total</b>\nNorth,<script>x()</script>\n",
                               "data/meta.json": b'{"k": "<img src=x onerror=1>"}'}, "Data")
        page = built["site"][next(k for k in built["site"] if "sales" in k)].decode()
        self.assertIn("<table", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>x()", page)
        meta = built["site"][next(k for k in built["site"] if "meta" in k)].decode()
        self.assertNotIn("<img", meta)
        self.assertEqual(built["skipped"], [])


class BundleUploadApiTests(AppTestCase):
    """The bundle through the real endpoints: checked, then deployed from the check token."""

    def setUp(self):
        super().setUp()
        self.login(STUDENT[0], STUDENT[2])

    def send(self, path, form):
        return self.client.post(path, data=form, content_type="multipart/form-data",
                                headers={"X-CSRF-Token": self.csrf()})

    def test_a_bundle_with_a_website_inside_is_checked_and_published(self):
        bundle = {"site.zip": zbytes({"index.html": "<h1>Orbit</h1>"}), "data.zip": zbytes({"x.csv": "a\n1\n"}),
                  "OWNER_GUIDE.md": "# private"}
        r = self.send("/api/projects/upload/check", {"file": (io.BytesIO(zbytes(bundle)), "bundle.zip")})
        self.assertEqual(r.status_code, 200, r.get_json())
        rep = r.get_json()["readiness"]
        self.assertTrue(rep["ready"], rep)
        self.assertEqual(rep["kind"], "static")
        self.assertTrue(any("site.zip" in w and "data.zip" in w for w in rep["warnings"]), rep["warnings"])
        r2 = self.send("/api/projects/upload", {"name": "Orbit", "check_token": r.get_json()["check_token"]})
        self.assertEqual(r2.status_code, 201, r2.get_json())
