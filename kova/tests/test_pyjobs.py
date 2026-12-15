"""Python batch / command-line projects (kova/pyjobs.py): classification, plans, checks, upload routing, access.

Regression for the NEXORA archive (15 Dec 2026): 7 Python scripts, 12 data files and 109 documents with no
web entry point were refused as "This project has no web application to run" although every script is an
executable command-line program. Such an upload is now a ``job`` deployment, never a static site.
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from kova import pyjobs, readiness
from kova.engine import _finish
from .base import ADMIN
from .test_platform import PlatformCase
from .test_uploads import make_zip

GEN = '''#!/usr/bin/env python3
"""Reference pack generator.
Usage: gen_pack.py <pack_dir> <private_dir>
"""
import csv, os, sys, random
PACK, PRIV = sys.argv[1], sys.argv[2]
os.makedirs(PACK, exist_ok=True)
'''
CHECK = '''import os, sys, json
kit, priv = sys.argv[1], sys.argv[2]
print("KIT IS SAFE")
'''
RELEASE = '''import argparse
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("release")
    ap.add_argument("--into", default="deploy")
    ap.parse_args()
if __name__ == "__main__":
    main()
'''
LIBRARY = "def helper(x):\n    return x * 2\n"


def nexora_like():
    files = {"scripts/gen_pack.py": GEN, "scripts/check_kit.py": CHECK, "scripts/release_extract.py": RELEASE,
             "OWNER_BLUEPRINT.md": "# Owner only\n", "private_answer_keys/answer_keys.json": "{}"}
    for i in range(10):
        files[f"reference_pack_source/tables/t{i}.csv"] = "id,value\n1,2\n"
    for i in range(30):
        files[f"reference_pack_source/documents/doc_{i}.md"] = f"# Document {i}\n"
    return files


class AnalysisTests(unittest.TestCase):
    def test_usage_argv_and_argparse_are_read_without_running(self):
        a = pyjobs.analyze_script("scripts/gen_pack.py", GEN, set())
        self.assertTrue(a["entry"])
        self.assertEqual([x["name"] for x in a["args"]], ["pack_dir", "private_dir"])
        self.assertEqual(a["third_party"], [])
        c = pyjobs.analyze_script("scripts/check_kit.py", CHECK, set())
        self.assertEqual([x["name"] for x in c["args"]], ["kit", "priv"])
        r = pyjobs.analyze_script("scripts/release_extract.py", RELEASE, set())
        self.assertTrue(r["argparse"])
        self.assertEqual([(x["name"], x["required"]) for x in r["args"]], [("release", True)])

    def test_a_library_module_is_not_an_entry_point(self):
        self.assertFalse(pyjobs.analyze_script("lib/helpers.py", LIBRARY, set())["entry"])

    def test_third_party_imports_are_listed_and_local_modules_are_not(self):
        a = pyjobs.analyze_script("main.py", "import pandas\nimport helpers\nfrom sklearn import svm\nprint(1)\n", {"helpers"})
        self.assertEqual(a["third_party"], ["pandas", "sklearn"])

    def test_syntax_errors_are_reported_not_raised(self):
        a = pyjobs.analyze_script("bad.py", "def (:\n", set())
        self.assertTrue(a["syntax_error"])
        self.assertFalse(a["entry"])

    def test_proposal_orders_creators_first_and_links_folders(self):
        files = nexora_like()
        analysis = pyjobs.analyze([p for p in files if p.endswith(".py")], files.get)
        plan = pyjobs.propose_plan(analysis)
        names = [s["argv"][1] for s in plan["steps"]]
        self.assertEqual(names[0], "src/scripts/gen_pack.py")             # "gen" creates
        self.assertEqual(names[-1], "src/scripts/check_kit.py")           # "check" verifies, last
        check = next(s for s in plan["steps"] if s["argv"][1].endswith("check_kit.py"))
        self.assertIn("out/private", check["argv"])                       # priv -> private_dir's folder
        self.assertTrue(plan["notes"])                                    # a proposal says what it guessed


class PlanValidationTests(unittest.TestCase):
    def test_only_python_scripts_under_src_or_out(self):
        ok = pyjobs.validate_plan({"steps": [{"argv": ["python", "src/a.py", "out/x", "--n", "3"]},
                                             {"argv": ["python", "out/kit/scripts/b.py"]}]})
        self.assertEqual(len(ok["steps"]), 2)
        for bad in (["bash", "-c", "rm -rf /"], ["python", "/etc/passwd.py"], ["python", "src/../../x.py"],
                    ["python", "src/a.py", "../../escape"], ["python", "src/a.py", "/abs"], ["python", "lib/a.py"],
                    ["python", "src/a.py", "x;rm"], ["python"]):
            with self.assertRaises(pyjobs.JobError, msg=bad):
                pyjobs.validate_plan({"steps": [{"argv": bad}]})
        with self.assertRaises(pyjobs.JobError):
            pyjobs.validate_plan({"steps": []})
        with self.assertRaises(pyjobs.JobError):
            pyjobs.validate_plan({"steps": [{"argv": ["python", "src/a.py"]}], "checks": [{"type": "shell"}]})
        with self.assertRaises(pyjobs.JobError):
            pyjobs.validate_plan({"steps": [{"argv": ["python", "src/a.py"]}],
                                  "checks": [{"type": "file_exists", "path": "../../secret"}]})


class CheckEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work, True)
        for base in ("out/pack", "src/pack"):
            (self.work / base).mkdir(parents=True)
            (self.work / base / "a.csv").write_text("id\n1\n")
        (self.work / "out/release.zip").write_bytes(b"x" * 100)
        (self.work / "logs").mkdir()
        (self.work / "logs/1.out").write_text("...\nKIT IS SAFE\n")

    def run_checks(self, checks):
        return pyjobs.evaluate_checks(self.work, {"checks": checks}, [{"n": 1, "name": "check", "status": "passed"}])

    def test_each_check_records_its_evidence(self):
        res = self.run_checks([{"type": "same_tree", "a": "out/pack", "b": "src/pack"},
                               {"type": "file_size", "path": "out/release.zip", "bytes": 100},
                               {"type": "stdout_contains", "step": "check", "text": "KIT IS SAFE"},
                               {"type": "file_exists", "path": "out/missing.txt"}])
        self.assertEqual([r["passed"] for r in res], [True, True, True, False])
        self.assertIn("identical", res[0]["evidence"])
        self.assertIn("missing", res[3]["evidence"])

    def test_a_changed_byte_fails_the_tree_comparison(self):
        (self.work / "out/pack/a.csv").write_text("id\n2\n")
        self.assertFalse(self.run_checks([{"type": "same_tree", "a": "out/pack", "b": "src/pack"}])[0]["passed"])

    def test_manifest_flags_private_files(self):
        (self.work / "out/private").mkdir()
        (self.work / "out/private/answer_keys.json").write_text("{}")
        files = {f["path"]: f for f in pyjobs.manifest(self.work, {"private": []})}
        self.assertTrue(files["out/private/answer_keys.json"]["private"])
        self.assertFalse(files["out/pack/a.csv"]["private"])
        self.assertNotIn("src/pack/a.csv", files)                         # the source is not an output


class ReadinessTests(unittest.TestCase):
    def check(self, files):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        z = tmp / "u.zip"
        z.write_bytes(make_zip(files).getvalue())
        return readiness.check(z, {"MAX_UPLOAD_MB": 50, "MAX_UPLOAD_FILES": 5000, "INSTANCE_DIR": str(tmp)})

    def test_nexora_like_archive_is_a_job_not_a_refusal_or_a_static_site(self):
        r = self.check(nexora_like())
        self.assertTrue(r["ready"], r["summary"])
        self.assertEqual((r["kind"], r["deploy_as"]), ("job", "job"))
        self.assertNotEqual(r["deploy_as"], "static")
        self.assertIn("isolated job", r["summary"])
        self.assertEqual(len(r["job"]["analysis"]["entry_points"]), 3)

    def test_wrapped_in_a_folder_still_a_job(self):
        r = self.check({"nexora-master/" + k: v for k, v in nexora_like().items()})
        self.assertEqual(r["kind"], "job")

    def test_modules_without_any_entry_point_are_still_refused(self):
        r = self.check({"lib/helpers.py": LIBRARY, "data/a.csv": "x\n", "README.md": "# x\n"})
        self.assertFalse(r["ready"])
        self.assertEqual(r["kind"], "scripts")

    def test_a_web_app_is_still_a_web_app(self):
        r = self.check({"app.py": "from flask import Flask\napp = Flask(__name__)\n", "requirements.txt": "flask\n",
                        "scripts/gen.py": GEN})
        self.assertNotEqual(r["kind"], "job")


class JobUploadTests(PlatformCase):
    def setUp(self):
        super().setUp()
        # Jobs need somewhere to run: here the host's pipeline runner (the VPS setup), never actually called.
        self.app.config.update(PIPELINES_RUNNER_URL="http://runner.invalid:8791", PIPELINES_RUNNER_TOKEN="t")
        self.login(ADMIN[0], ADMIN[2])

    def upload(self, files, name="Batch Project"):
        data = make_zip(files)
        return self.client.post("/api/projects/upload", data={"name": name, "file": (data, "p.zip")},
                                content_type="multipart/form-data", headers={"X-CSRF-Token": self.csrf()})

    def test_upload_becomes_a_job_deployment_and_runs_the_job_handler(self):
        seen = []

        def fake_run(conn, cfg, dep, project, beat):
            seen.append(dep["provider"])
            _finish(conn, dep, project, "ready")
        with mock.patch("kova.pyjobs.run_job", side_effect=fake_run):
            r = self.upload(nexora_like())
            self.assertEqual(r.status_code, 201, r.get_json())
            dep = self.wait(r.get_json()["deployment_id"])
        self.assertEqual(dep["status"], "ready")
        self.assertEqual(seen, ["job"])
        row = self.app_conn().execute("SELECT provider FROM deployments WHERE id = ?", (dep["id"],)).fetchone()
        self.assertEqual(row["provider"], "job")

    def test_results_are_private_to_the_project(self):
        with mock.patch("kova.pyjobs.run_job", side_effect=lambda c, cfg, d, p, b: _finish(c, d, p, "failed", error="x")):
            r = self.upload(nexora_like())
            dep_id = r.get_json()["deployment_id"]
            self.wait(dep_id)
        pid = self.app_conn().execute("SELECT project_id FROM deployments WHERE id = ?", (dep_id,)).fetchone()[0]
        work = pyjobs.run_dir(self.app.config, pid, dep_id)
        (work / "out/private").mkdir(parents=True)
        (work / "out/private/answer_keys.json").write_text('{"mrr": 1}')
        (work / "results.json").write_text(json.dumps({"files": pyjobs.manifest(work, {"private": []}), "steps": [],
                                                       "checks": [], "plan": {"steps": []}}))
        url = f"/api/deployments/{dep_id}/results/file?path=out/private/answer_keys.json"
        self.assertTrue(self.client.get(url).get_json()["private"])            # not shown by accident
        self.assertEqual(self.client.get(url + "&reveal=1").get_json()["text"], '{"mrr": 1}')
        self.assertEqual(self.client.get(f"/api/deployments/{dep_id}/results/file?path=../../kova.db").status_code, 404)
        self.client.post("/api/auth/logout", headers={"X-CSRF-Token": self.csrf()})
        self.as_student()
        self.assertEqual(self.client.get(f"/api/deployments/{dep_id}/results").status_code, 404)
        self.assertEqual(self.client.get(url + "&reveal=1").status_code, 404)


class JobBackendTests(PlatformCase):
    """Where Python jobs run, and that a server with neither backend refuses them (as before Python jobs existed)."""

    def setUp(self):
        super().setUp()
        self.login(ADMIN[0], ADMIN[2])

    def test_backend_selection(self):
        cfg = {"LOCAL_DOCKER": False, "PIPELINES_RUNNER_URL": "", "PIPELINES_RUNNER_TOKEN": ""}
        self.assertIsNone(pyjobs.backend(cfg))
        self.assertEqual(pyjobs.backend(cfg | {"PIPELINES_RUNNER_URL": "http://r", "PIPELINES_RUNNER_TOKEN": "t"}), "runner")
        self.assertIsNone(pyjobs.backend(cfg | {"PIPELINES_RUNNER_URL": "http://r", "PIPELINES_RUNNER_TOKEN": "t",
                                                "PIPELINE_IMAGES": "node:20-alpine"}))   # Python image not allowed
        self.assertEqual(pyjobs.backend(cfg | {"LOCAL_DOCKER": True}), "local")

    def test_without_a_backend_python_scripts_are_refused(self):
        self.app.config.update(LOCAL_DOCKER=False, PIPELINES_RUNNER_URL="", PIPELINES_RUNNER_TOKEN="")
        r = self.client.post("/api/projects/upload", data={"name": "Batch", "file": (make_zip(nexora_like()), "p.zip")},
                             content_type="multipart/form-data", headers={"X-CSRF-Token": self.csrf()})
        self.assertEqual(r.status_code, 422)
        self.assertIn("no web application", r.get_json()["error"])

    def test_the_runner_backend_runs_the_job_and_keeps_its_results(self):
        """The runner contract: install with network, then the steps without network in one workspace; the
        generated files come back as the artifact archive. The fake runner executes the job script itself."""
        import base64, io, os, subprocess, sys, tarfile
        self.app.config.update(LOCAL_DOCKER=False, PIPELINES_RUNNER_URL="http://runner.invalid:8791", PIPELINES_RUNNER_TOKEN="t")
        calls, ws_root = [], Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, ws_root, True)

        def fake_runner(cfg, path, body, timeout):
            calls.append((path, {k: v for k, v in body.items() if k != "source_b64"}))
            if path != "/run":
                return {"ok": True}
            ws = ws_root / body["run_key"]
            ws.mkdir(exist_ok=True)
            if body.get("source_b64"):
                tarfile.open(fileobj=io.BytesIO(base64.b64decode(body["source_b64"]))).extractall(ws)
            runner = (ws / "runner.py").read_text()
            env = dict(os.environ, CODESKYS_JOB_DIR=str(ws), PYTHONPATH="")
            p = subprocess.run([sys.executable, "-c", runner], env=env, capture_output=True, text=True)
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                tar.add(ws, arcname=".")
            return {"status": "success", "exit_code": p.returncode, "logs": p.stdout + p.stderr,
                    "artifacts_b64": base64.b64encode(buf.getvalue()).decode()}

        files = {"make_report.py": "import json\nif __name__ == '__main__':\n    json.dump({'total': 42}, open('report.json', 'w'))\n"}
        with mock.patch("kova.pipelines._runner", side_effect=fake_runner):
            r = self.client.post("/api/projects/upload", data={"name": "Report job", "file": (make_zip(files), "p.zip")},
                                 content_type="multipart/form-data", headers={"X-CSRF-Token": self.csrf()})
            self.assertEqual(r.status_code, 201, r.get_json())
            dep = self.wait(r.get_json()["deployment_id"])
        self.assertEqual(dep["status"], "ready", dep.get("error"))
        run = [b for path, b in calls if path == "/run"]
        self.assertEqual(len(run), 1)                        # no requirements.txt: no install call
        self.assertFalse(run[0]["network"])
        self.assertEqual(run[0]["image"], pyjobs.IMAGE)
        self.assertIn(("/cleanup", {"run_key": run[0]["run_key"]}), calls)
        res = self.client.get(f"/api/deployments/{dep['id']}/results").get_json()
        self.assertIn("report.json", [f["path"] for f in res["files"]])
        self.assertTrue(all(not f["path"].startswith(("src/", ".deps/")) for f in res["files"]))
