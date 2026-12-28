"""Independent checks of the synthetic evaluation runner and its failure paths."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import verify_release as release


class ReleaseReproducibilityTests(unittest.TestCase):
    def test_inventory_covers_every_synthetic_evaluator(self):
        release.check_inventory()
        self.assertGreater(len(release.EVALUATORS), 0)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "scripts").mkdir()
            with self.assertRaisesRegex(ValueError, "inventory"):
                release.check_inventory(root)
            for name in release.EVALUATORS:
                (root / "scripts" / f"evaluate_{name}.py").touch()
            release.check_inventory(root)
            (root / "scripts" / "evaluate_extra.py").touch()
            with self.assertRaisesRegex(ValueError, "inventory"):
                release.check_inventory(root)

    def test_identical_raw_output_required_and_utf8_child_for_cp1252(self):
        payload = {"metrics": release.EVALUATORS["access_screening"], "label": "\u2713",
                   "cases": [{"scenario": "fixture-1"}, {"scenario": "fixture-2"}]}
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        child = SimpleNamespace(stdout=raw, stderr=b"")
        with patch.object(release, "run_step", side_effect=[child, child]) as runner:
            proof = release.evaluator("access_screening")
            self.assertEqual(runner.call_count, 2)
            self.assertEqual(proof["fixture_rows"], 2)
            self.assertTrue(proof["byte_identical"])
            self.assertEqual(proof["captured_stdout_sha256"], hashlib.sha256(raw).hexdigest())
        with patch.object(release, "run_step", side_effect=[child, SimpleNamespace(stdout=raw + b" ")]):
            with self.assertRaisesRegex(ValueError, "differs"):
                release.evaluator("access_screening")
        with patch.dict(os.environ, {"PYTHONIOENCODING": "cp1252:strict", "PYTHONUTF8": "0"}):
            result = release.run_step(["-c", "print(chr(10003))"], "UTF-8 child check")
        self.assertEqual(result.stdout.decode("utf-8").strip(), "\u2713")

    def test_empty_rows_and_changed_or_absent_metrics_fail(self):
        valid = release.EVALUATORS["access_screening"]
        rows = [{"case": 1}, {"case": 2}]
        for metrics in ({}, valid | {"model_calls": 1}, valid | {"mismatches": False},
                        valid | {"external_provider_requests": 1}, valid | {"controlled_cases": 1}):
            with self.subTest(metrics=metrics), self.assertRaises(ValueError):
                release.validate("access_screening", {"metrics": metrics, "cases": rows})
        for bad in (None, [], rows[:1], rows * 2, [None, None], [1, 2]):
            with self.subTest(rows=bad), self.assertRaises(ValueError):
                release.validate("access_screening", {"metrics": valid, "cases": bad})

    def test_worker_audit_hook_blocks_external_addresses_even_if_error_caught(self):
        hooks = []

        def simulated_fixture(*args, **kwargs):
            guard, = hooks
            guard("socket.connect", (None, ("127.0.0.1", 1234)))
            with self.assertRaises(PermissionError):
                guard("socket.connect", (None, ("192.0.2.1", 443)))
            with self.assertRaises(PermissionError):
                guard("socket.getaddrinfo", ("example.invalid",))

        with patch.object(release.sys, "addaudithook", side_effect=hooks.append), \
                patch.object(release.runpy, "run_module", side_effect=simulated_fixture):
            with self.assertRaisesRegex(RuntimeError, "network attempt"):
                release.worker("access_screening")


if __name__ == "__main__":
    unittest.main()
