import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import image_runtime as runtime


class ImageRuntimeRepairTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.api = SimpleNamespace(ROOT=base, DATA=base / "data")
        self.root, models = runtime.paths(self.api)
        (self.root / "venv/bin").mkdir(parents=True)
        (self.root / "venv/bin/python").touch()
        (self.root / "ready.json").write_text(json.dumps({"version": runtime.VERSION}))
        self.marker = self.root / "modern.json"
        models.mkdir(parents=True)
        self.weights = models / "existing.safetensors"
        self.weights.write_bytes(b"existing model")
        self.calls = []

    def record(self, failures=None):
        failures = dict(failures or {})
        def fake(api, args, root, stage, *a, **kw):
            self.calls.append((stage, [str(x) for x in args]))
            if failures.get(stage, 0):
                failures[stage] -= 1
                raise ValueError(stage + ": test failure")
        return patch.object(runtime, "run", side_effect=fake)

    def stages(self):
        return [stage for stage, args in self.calls]

    def test_pins_and_checks(self):
        with self.record():
            runtime.ensure_modern(self.api)
        self.assertTrue(runtime.modern_installed(self.root))
        self.assertEqual((self.root / "cuda-constraints.txt").read_text().splitlines(), list(runtime.CUDA_PACKAGES))
        args = dict(self.calls)["Updating direct image pipeline libraries"]
        self.assertIn("--constraint", args)
        self.assertNotIn("--upgrade", args)
        self.assertIn("Checking image library dependency consistency", self.stages())
        self.assertIn("Checking GPU and CUDA", self.stages())
        self.assertEqual(self.weights.read_bytes(), b"existing model")

    def test_repairs_cuda_pair_once(self):
        with self.record({"Checking PyTorch / TorchVision native operators": 1}):
            runtime.ensure_modern(self.api)
        stage = "Repairing matched CUDA PyTorch / TorchVision"
        self.assertEqual(self.stages().count(stage), 1)
        args = dict(self.calls)[stage]
        self.assertIn(runtime.CUDA_INDEX, args)
        self.assertIn("--reinstall-package", args)
        for package in runtime.CUDA_PACKAGES:
            self.assertIn(package, args)
        self.assertTrue(runtime.modern_installed(self.root))
        self.assertEqual(self.weights.read_bytes(), b"existing model")

    def test_repairs_failed_clip_import(self):
        with self.record({"Checking modern pipeline support": 1}):
            runtime.ensure_modern(self.api)
        self.assertEqual(self.stages().count("Repairing image processor libraries"), 1)
        self.assertNotIn("Repairing matched CUDA PyTorch / TorchVision", self.stages())
        self.assertTrue(runtime.modern_installed(self.root))

    def test_persistent_import_error_does_not_mark_ready(self):
        with self.record({"Checking modern pipeline support": 2}):
            with self.assertRaises(ValueError):
                runtime.ensure_modern(self.api)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.weights.read_bytes(), b"existing model")

    def test_broken_existing_cuda_pair_invalidates_marker(self):
        self.marker.write_text(json.dumps({"version": runtime.MODERN_VERSION}))
        with self.record({"Checking PyTorch / TorchVision native operators": 2}):
            with self.assertRaises(ValueError):
                runtime.ensure_modern(self.api)
        self.assertFalse(self.marker.exists())

    def test_cancel_does_not_reinstall(self):
        with self.record({"Checking PyTorch / TorchVision native operators": 1}), patch.object(runtime, "check", side_effect=ValueError("Operation cancelled")):
            with self.assertRaisesRegex(ValueError, "cancelled"):
                runtime.ensure_modern(self.api)
        self.assertNotIn("Repairing matched CUDA PyTorch / TorchVision", self.stages())
        self.assertFalse(self.marker.exists())

    def test_healthy_existing_runtime_not_reinstalled_on_driver_error(self):
        self.marker.write_text(json.dumps({"version": runtime.MODERN_VERSION}))
        with self.record({"Checking GPU and CUDA": 1}):
            with self.assertRaises(ValueError):
                runtime.ensure_modern(self.api)
        self.assertEqual(self.stages(), ["Checking PyTorch / TorchVision native operators", "Checking modern pipeline support", "Checking GPU and CUDA"])

    def test_diagnostics_keep_original_error_and_wrapper(self):
        log = self.root / "install.log"
        previous = b"RuntimeError: unrelated previous failure\n"
        log.write_bytes(previous + b"RuntimeError: operator torchvision::nms does not exist\n" + b"  traceback line\n" * 200 + b"RuntimeError: Failed to import CLIPImageProcessor\n")
        summary = runtime.failure_summary(log, len(previous))
        self.assertIn("operator torchvision::nms does not exist", summary)
        self.assertIn("Failed to import CLIPImageProcessor", summary)
        self.assertNotIn("unrelated previous failure", summary)
