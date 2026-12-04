"""Runtime images removed by the host's nightly image cleanup are pulled again before a run (4 Dec 2026:
Coolify's forced Docker cleanup had removed every idle function and pipeline image on the VPS)."""
import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeDocker:
    def __init__(self, present):
        self.present, self.calls = set(present), []

    def __call__(self, args, **kw):
        self.calls.append(args[:3])
        if args[1:3] == ["image", "inspect"]:
            return subprocess.CompletedProcess(args, 0 if args[3] in self.present else 1)
        if args[1] == "pull":
            self.present.add(args[-1])
            return subprocess.CompletedProcess(args, 0)
        raise AssertionError(args)


class FunctionImages(unittest.TestCase):
    def setUp(self):
        self.r = load("fn_runner", "infra/functions/runner.py")

    def test_missing_image_is_pulled_once(self):
        d = FakeDocker([])
        with mock.patch.object(self.r.subprocess, "run", d):
            self.assertTrue(self.r.ensure_image("python:3.12-alpine"))
            self.assertTrue(self.r.ensure_image("python:3.12-alpine"))
        self.assertEqual([c for c in d.calls if c[1] == "pull"], [["docker", "pull", "-q"]])

    def test_invoke_reports_an_image_that_cannot_be_pulled(self):
        fail = lambda args, **kw: subprocess.CompletedProcess(args, 1)        # noqa: E731
        with mock.patch.object(self.r.subprocess, "run", fail), mock.patch.object(self.r.subprocess, "Popen") as popen:
            out = self.r.run({"runtime": "python3.12", "code": "x", "invocation_id": "inv-1"})
        self.assertEqual(out["status"], "error")
        self.assertIn("not available", out["error"])
        popen.assert_not_called()


class PipelineImages(unittest.TestCase):
    def setUp(self):
        with mock.patch.dict("os.environ", {"CODESKYS_PIPELINE_IMAGES": "node:20-alpine, python:3.12-slim"}):
            self.r = load("pl_runner", "infra/pipelines/runner.py")

    def test_allowed_missing_image_is_pulled(self):
        d = FakeDocker([])
        with mock.patch.object(self.r.subprocess, "run", d):
            self.r.ensure_image("python:3.12-slim")
        self.assertIn(["docker", "pull", "-q"], d.calls)

    def test_unlisted_image_is_refused_without_a_pull(self):
        d = FakeDocker([])
        with mock.patch.object(self.r.subprocess, "run", d):
            with self.assertRaises(self.r.RunnerError):
                self.r.ensure_image("evil/miner:latest")
        self.assertNotIn(["docker", "pull", "-q"], d.calls)

    def test_present_image_is_not_pulled(self):
        d = FakeDocker(["alpine:3.20"])
        with mock.patch.object(self.r.subprocess, "run", d):
            self.r.ensure_image("alpine:3.20")                # present: fine even though not listed
        self.assertEqual(d.calls, [["docker", "image", "inspect"]])
