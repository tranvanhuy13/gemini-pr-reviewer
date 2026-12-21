import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "ci_checks", Path(__file__).resolve().parents[1] / "scripts" / "run_ci_checks.py"
)
ci = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci)


class CIChecksTests(unittest.TestCase):
    def test_ruff_and_mypy_findings_have_stable_locations_and_rule_ids(self):
        ruff = json.dumps([{"code": "F821", "filename": str(ci.ROOT / "example.py"),
                            "location": {"row": 3}, "message": "Undefined name"}])
        finding = ci.normalize_findings("ruff", ruff)[0]
        self.assertEqual(finding["path"], "example.py")
        self.assertEqual(finding["line"], 3)
        finding = ci.normalize_findings("mypy", "example.py:4: error: Wrong type  [arg-type]\n")[0]
        self.assertEqual(finding["rule_id"], "arg-type")
        self.assertEqual(finding["line"], 4)

    def test_failed_or_timed_out_check_does_not_skip_remaining_checks_or_summary(self):
        for failed in (subprocess.CompletedProcess([], 1, "[]", "lint failed"),
                       subprocess.TimeoutExpired(["ruff"], 180)):
            with self.subTest(failed=failed), tempfile.TemporaryDirectory() as temp:
                reports = Path(temp)
                effects = [failed, subprocess.CompletedProcess([], 0, "Success", ""),
                           subprocess.CompletedProcess([], 0, "", "Ran 1 test\nOK")]
                with patch.object(ci, "REPORTS", reports), patch.object(
                    ci.subprocess, "run", side_effect=effects
                ) as run, patch.dict(ci.os.environ, {"CI_HEAD_SHA": "a" * 40,
                                                    "CI_HEAD_REPOSITORY": "owner/repo"}):
                    self.assertEqual(ci.main(), 1)
                summary = json.loads((reports / "00-summary.json").read_text(encoding="utf-8"))
                self.assertEqual(run.call_count, 3)
                self.assertEqual(summary["head_sha"], "a" * 40)
                self.assertEqual(summary["head_repository"], "owner/repo")
                self.assertEqual(summary["checks"][1]["status"], "passed")
                self.assertIn(summary["checks"][0]["status"], ("failed", "error"))
                self.assertTrue((reports / "unittest.log").exists())

    def test_all_pass_and_large_logs_are_bounded(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(ci, "REPORTS", Path(temp)), patch.object(
            ci.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "x" * 50_000, "")
        ), patch.dict(ci.os.environ, {"CI_HEAD_SHA": "a" * 40}):
            self.assertEqual(ci.main(), 0)
            summary = json.loads((Path(temp) / "00-summary.json").read_text(encoding="utf-8"))
            self.assertTrue(all(check["output_truncated"] for check in summary["checks"]))
            self.assertEqual(len((Path(temp) / "ruff.log").read_text(encoding="utf-8")), 32_000)


if __name__ == "__main__":
    unittest.main()
