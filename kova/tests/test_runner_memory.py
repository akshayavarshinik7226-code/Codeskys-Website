"""Host runners: memory caps per container and the free-RAM guard that keeps headroom on the VPS."""
import importlib.util
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / "infra"


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fn = load("fn_runner_mem", "functions/runner.py")
pl = load("pl_runner_mem", "pipelines/runner.py")


class MemoryGuard(unittest.TestCase):
    def test_off_by_default(self):
        for mod in (fn, pl):
            with mock.patch.object(mod, "MIN_FREE_MB", 0), mock.patch.object(mod, "mem_available_mb", return_value=10):
                self.assertFalse(mod.low_memory(4096))

    def test_refuses_when_headroom_would_drop_below_minimum(self):
        for mod in (fn, pl):
            with mock.patch.object(mod, "MIN_FREE_MB", 2048), mock.patch.object(mod, "mem_available_mb", return_value=3000):
                self.assertFalse(mod.low_memory(512))      # 2488 left
                self.assertTrue(mod.low_memory(1024))      # 1976 left

    def test_unknown_memory_does_not_block(self):
        for mod in (fn, pl):
            with mock.patch.object(mod, "MIN_FREE_MB", 2048), mock.patch.object(mod, "mem_available_mb", return_value=None):
                self.assertFalse(mod.low_memory(1024))

    def test_pipeline_job_memory_is_capped(self):
        with mock.patch.object(pl, "MAX_MEMORY", 1536):
            self.assertEqual(pl.job_memory({"memory_mb": 4096}), 1536)
            self.assertEqual(pl.job_memory({"memory_mb": 64}), 128)
            self.assertEqual(pl.job_memory({}), 1024)


if __name__ == "__main__":
    unittest.main()
