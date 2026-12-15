"""Planning and running multi-stage Python jobs (kova.pyjobs): installed tools, data flow between steps, checks before
running, unambiguous path correction, precise diagnostics and resuming at a failed step. The project here has its own
names on purpose: nothing in the engine may depend on one project's script names."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from kova import pyjobs

PACK = '''"""Pack a project into one archive.
Usage: python bin/pack.py [--project-dir .] [--out bundle.zip]"""
import argparse, hashlib, json, os, zipfile
ap = argparse.ArgumentParser()
ap.add_argument("--project-dir", default=".")
ap.add_argument("--out", default="bundle.zip")
a = ap.parse_args()
files = {}
with zipfile.ZipFile(a.out, "w") as z:
    for root, _, names in os.walk(a.project_dir):
        for n in names:
            p = os.path.join(root, n); rel = os.path.relpath(p, a.project_dir).replace(os.sep, "/")
            data = open(p, "rb").read(); files[rel] = hashlib.sha256(data).hexdigest(); z.writestr(rel, data)
    z.writestr("BUNDLE_MANIFEST.json", json.dumps({"files": files}))
print("packed", len(files))
'''
CHECK = '''"""Check a bundle.
Usage: python bin/check.py <bundle>"""
import hashlib, json, sys, zipfile
z = zipfile.ZipFile(sys.argv[1]); m = json.loads(z.read("BUNDLE_MANIFEST.json"))["files"]
bad = [n for n, h in m.items() if hashlib.sha256(z.read(n)).hexdigest() != h]
print("BUNDLE IS VALID" if not bad else "BAD " + ",".join(bad)); sys.exit(1 if bad else 0)
'''
UNPACK = '''"""Unpack a checked bundle.
Usage: python bin/unpack.py <bundle> [--into unpacked]"""
import argparse, os, subprocess, sys, zipfile
ap = argparse.ArgumentParser(); ap.add_argument("bundle"); ap.add_argument("--into", default="unpacked"); a = ap.parse_args()
v = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check.py")
if subprocess.call([sys.executable, v, a.bundle]) != 0:
    sys.exit("Bundle is not valid. Nothing was unpacked.")
zipfile.ZipFile(a.bundle).extractall(a.into); print("unpacked into", a.into)
'''
MAKE = '''"""Make the tool bundle.
Usage: make_bundle.py <out_dir>"""
import os, sys
OUT = sys.argv[1]
def put(rel, text):
    p = os.path.join(OUT, rel); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "w").write(text)
here = os.path.dirname(__file__)
put("bin/pack.py", open(os.path.join(here, "tool_pack_src.py")).read())
put("bin/check.py", open(os.path.join(here, "tool_check_src.py")).read())
put("bin/unpack.py", open(os.path.join(here, "tool_unpack_src.py")).read())
put("README.md", "tools")
'''
FILES = {"scripts/make_bundle.py": MAKE, "scripts/tool_pack_src.py": PACK, "scripts/tool_check_src.py": CHECK,
         "scripts/tool_unpack_src.py": UNPACK}


def analysis(files=FILES):
    return pyjobs.analyze(list(files), files.get)


class PlanningTests(unittest.TestCase):
    def test_installs_and_sibling_references_are_found(self):
        a = analysis()
        self.assertEqual({(i["source"], i["target"]) for i in a["installs"]},
                         {("scripts/tool_pack_src.py", "bin/pack.py"), ("scripts/tool_check_src.py", "bin/check.py"),
                          ("scripts/tool_unpack_src.py", "bin/unpack.py")})
        self.assertEqual(a["missing_refs"]["scripts/tool_unpack_src.py"], {"installed": ["check.py"], "absent": []})

    def test_plan_runs_installed_copies_in_dependency_order(self):
        plan = pyjobs.validate_plan(pyjobs.propose_plan(analysis()))
        argv = [s["argv"] for s in plan["steps"]]
        self.assertEqual(argv[0], ["python", "src/scripts/make_bundle.py", "out/bundle"])
        rest = {a[1]: a for a in argv[1:]}
        self.assertEqual(rest["out/bundle/bin/pack.py"][2:], ["--project-dir", "out/bundle", "--out", "out/bundle.zip"])
        self.assertEqual(rest["out/bundle/bin/check.py"][2:], ["out/bundle.zip"])
        self.assertEqual(rest["out/bundle/bin/unpack.py"][2:], ["out/bundle.zip", "--into", "out/unpacked"])
        order = [a[1] for a in argv]
        self.assertLess(order.index("out/bundle/bin/pack.py"), order.index("out/bundle/bin/check.py"))
        self.assertLess(order.index("out/bundle/bin/check.py"), order.index("out/bundle/bin/unpack.py"))   # it runs check.py
        self.assertNotIn("cycle", " ".join(plan["notes"]))
        self.assertIn({"type": "archive_valid", "name": "bundle.zip is a valid archive", "path": "out/bundle.zip"}, plan["checks"])

    def test_running_a_template_in_place_is_refused_before_anything_runs(self):
        work = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, work, True)
        for rel, text in FILES.items():
            (work / "src" / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / "src" / rel).write_text(text)
        plan = {"steps": [{"name": "unpack", "argv": ["python", "src/scripts/tool_unpack_src.py", "out/x.zip"]}]}
        errors, _ = pyjobs.preflight(plan, analysis(), work)
        self.assertTrue(errors)
        self.assertIn("check.py", errors[0])
        self.assertIn("bin/unpack.py", errors[0])                       # says where the working copy is
        plan = {"steps": [{"name": "x", "argv": ["python", "out/nowhere/run.py"]}]}
        self.assertIn("no earlier step writes", pyjobs.preflight(plan, analysis(), work)[0][0])


class RunnerScriptTests(unittest.TestCase):
    """The in-container job script, run here with this Python (the container adds isolation, not behaviour)."""

    def setUp(self):
        self.work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.work, True)
        for rel, text in FILES.items():
            (self.work / "src" / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.work / "src" / rel).write_text(text)
        (self.work / "runner.py").write_text(pyjobs.RUNNER)

    def run_plan(self, plan):
        (self.work / "plan.json").write_text(json.dumps(plan))
        subprocess.run([sys.executable, str(self.work / "runner.py")], cwd=self.work, check=True,
                       env=dict(os.environ, CODESKYS_JOB_DIR=str(self.work), PYTHONPATH=""))
        return json.loads((self.work / "logs" / "progress.json").read_text())["steps"]

    def test_the_proposed_plan_runs_every_stage(self):
        plan = pyjobs.validate_plan(pyjobs.propose_plan(analysis()))
        steps = self.run_plan(plan)
        self.assertEqual([s["status"] for s in steps], ["passed"] * 4, steps)
        self.assertTrue((self.work / "out" / "unpacked" / "BUNDLE_MANIFEST.json").is_file())
        checks = pyjobs.evaluate_checks(self.work, plan, steps)
        self.assertTrue(all(c["passed"] for c in checks), checks)
        self.assertIn("match the SHA-256 sums", next(c for c in checks if c["type"] == "archive_valid")["evidence"])

    def test_an_unambiguous_wrong_path_is_corrected_and_recorded(self):
        steps = self.run_plan({"steps": [
            {"name": "make", "argv": ["python", "src/scripts/make_bundle.py", "out/b"], "timeout_s": 60},
            {"name": "pack", "argv": ["python", "out/wrong/bin/pack.py", "--project-dir", "out/b", "--out", "out/b.zip"],
             "timeout_s": 60}]})
        self.assertEqual(steps[1]["status"], "passed")
        self.assertEqual(steps[1]["resolved"], {"from": "out/wrong/bin/pack.py", "to": "out/b/bin/pack.py"})

    def test_a_missing_script_stops_with_a_precise_reason(self):
        steps = self.run_plan({"steps": [{"name": "nothing", "argv": ["python", "out/none/verify_everything.py"],
                                          "timeout_s": 60}]})
        self.assertEqual(steps[0]["status"], "missing")
        self.assertIn("no earlier step wrote it", steps[0]["error"])

    def test_resume_keeps_passed_steps_and_runs_from_the_failed_one(self):
        plan = pyjobs.validate_plan(pyjobs.propose_plan(analysis()))
        first = self.run_plan(plan)
        (self.work / "results.json").write_text(json.dumps({"steps": first}))
        new = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, new, True)
        shutil.copytree(self.work / "src", new / "src")
        shutil.rmtree(self.work / "out" / "unpacked")                   # pretend step 4 had not produced anything
        n = pyjobs.restore_steps(new, self.work, plan, 4)
        self.assertEqual(n, 4)
        self.assertTrue((new / "out" / "bundle.zip").is_file())
        (new / "runner.py").write_text(pyjobs.RUNNER)
        (new / "plan.json").write_text(json.dumps(dict(plan, start_step=4)))
        subprocess.run([sys.executable, str(new / "runner.py")], cwd=new, check=True,
                       env=dict(os.environ, CODESKYS_JOB_DIR=str(new), PYTHONPATH=""))
        steps = json.loads((new / "logs" / "progress.json").read_text())["steps"]
        self.assertEqual([s.get("reused", False) for s in steps], [True, True, True, False])
        self.assertTrue(all(s["status"] == "passed" for s in steps))
        changed = json.loads(json.dumps(plan)); changed["steps"][1]["argv"].append("--extra")
        with self.assertRaises(pyjobs.JobError):
            pyjobs.restore_steps(Path(tempfile.mkdtemp()), self.work, changed, 4)


class ArchiveReportTests(unittest.TestCase):
    def test_unsafe_and_damaged_archives_are_rejected(self):
        d = Path(tempfile.mkdtemp()); self.addCleanup(shutil.rmtree, d, True)
        with zipfile.ZipFile(d / "evil.zip", "w") as z:
            z.writestr("../escape.txt", "x")
        self.assertFalse(pyjobs.archive_report(d / "evil.zip")[0])
        with zipfile.ZipFile(d / "m.zip", "w") as z:
            z.writestr("a.txt", "one")
            z.writestr("MANIFEST.json", json.dumps({"files": {"a.txt": "0" * 64}}))
        ok, why = pyjobs.archive_report(d / "m.zip")
        self.assertFalse(ok)
        self.assertIn("differ", why)
        self.assertEqual(pyjobs.archive_report(d / "none.zip"), (False, "missing"))
