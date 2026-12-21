import json
import unittest

import app
from testcase_selection import FocusedContext, added_lines, compact_ci, eligible_changes, focused_description

SHA = "a" * 40


def report(path="quiz.py", line=2, sha=SHA, repository="owner/repo", status="failed"):
    summary = {"schema_version": 1, "head_sha": sha, "head_repository": repository,
               "checks": [{"tool": "ruff", "status": status}], "findings": [{
                   "tool": "ruff", "rule_id": "F821", "path": path, "line": line,
                   "message": "Undefined name", "head_sha": sha,
               }]}
    return {"reports": [{"artifact": "gwen-ci-context", "head_sha": SHA,
                         "text": "File: 00-summary.json\n" + json.dumps(summary) + "\nFile: ruff.log\n" + "RAW_LOG" * 1000}], "notes": []}


def changed(path="quiz.py", lines=(2,)):
    return [{"filename": path, "testcase_lines": list(lines)}]


class CINormalizationTests(unittest.TestCase):
    def test_ci_is_compact_structured_and_excludes_raw_logs(self):
        original = report()
        ci = compact_ci(original, SHA, "owner/repo")
        self.assertEqual(ci["checks"], [{"tool": "ruff", "status": "failed"}])
        self.assertEqual(ci["findings"][0]["line"], 2)
        self.assertNotIn("RAW_LOG", json.dumps(ci))
        self.assertLess(len(json.dumps(ci)), len(json.dumps(original)) / 10)

    def test_wrong_sha_repository_or_inconsistent_status_cannot_exclude_lines(self):
        for params in ({"sha": "b" * 40}, {"repository": "other/repo"}, {"status": "passed"}):
            with self.subTest(params=params):
                ci = compact_ci(report(**params), SHA, "owner/repo")
                self.assertEqual(ci["findings"], [])

    def test_latest_pass_takes_precedence_over_older_failed_check(self):
        newest = report(status="passed")
        newest["reports"] += report()["reports"]
        ci = compact_ci(newest, SHA, "owner/repo")
        self.assertEqual(ci["findings"], [])

    def test_malformed_or_truncated_summary_stays_unknown(self):
        artifacts = report()
        artifacts["reports"][0]["text"] = '{"head_sha":'
        ci = compact_ci(artifacts, SHA, "owner/repo")
        self.assertEqual(ci["checks"], [])
        self.assertEqual(ci["findings"], [])
        self.assertTrue(ci["notes"])

    def test_only_actual_diagnosed_added_line_is_excluded(self):
        files = [{"filename": "quiz.py", "patch": "@@ -1,2 +1,3 @@\n def quiz():\n+    missing()\n+    return 1\n-    return 0"}]
        ci = compact_ci(report(), SHA, "owner/repo")
        eligible, count = eligible_changes(files, ci)
        self.assertEqual(count, 1)
        self.assertEqual(eligible[0]["testcase_lines"], [3])
        self.assertEqual(added_lines(files[0]["patch"]), {2, 3})


class FocusedContextTests(unittest.TestCase):
    def test_method_includes_constructor_and_direct_helper_without_whole_class(self):
        source = {"files": {"quiz.py": "class Quiz:\n"
                             "    def __init__(self, scale):\n        self.scale = scale\n"
                             "    def score(self, n):\n        return self.clamp(n) * self.scale\n"
                             "    def clamp(self, n):\n        return min(n, 1)\n"
                             "    def unrelated(self):\n        return 'UNRELATED_METHOD'\n"}, "notes": []}
        focus = FocusedContext(source, changed(lines=(5,)), {"findings": []})
        text = json.dumps(focus.fragments)
        self.assertIn("def __init__", text)
        self.assertIn("def clamp", text)
        self.assertIn("class Quiz:", text)
        self.assertNotIn("UNRELATED_METHOD", text)

    def test_keeps_target_helper_and_related_test_without_unrelated_bodies(self):
        target = 'def score(n):\n    """Return 25 for n=1."""\n    return scale(n)\n'
        helper = '\ndef scale(n):\n    return n // 4 * 100\n'
        unrelated = "".join(f'\ndef unrelated_{index}():\n    return "' + "UNRELATED" * 20 + '"\n' for index in range(100))
        source = {"files": {"quiz.py": target + helper + unrelated,
                             "tests/test_quiz.py": "import quiz\ndef test_score():\n    assert quiz.score(4) == 100\n"
                             "def test_other():\n    assert 'OTHER_TEST'\n"}, "notes": []}
        focus = FocusedContext(source, changed(lines=(3,)), {"findings": [], "checks": [], "notes": []})
        payload = focus.payload(SHA, "Test", "score(1) must return 25")
        encoded = json.dumps(payload)
        self.assertNotIn("UNRELATED", encoded)
        self.assertNotIn("OTHER_TEST", encoded)
        self.assertIn("def scale", encoded)
        self.assertIn("def test_score", encoded)
        self.assertEqual(focus.candidates[0]["changed_lines"], [3])
        self.assertEqual(payload["source_context"]["fragments"][0]["start_line"], 1)
        self.assertLess(len(encoded), len(json.dumps(source)) / 4)
        self.assertTrue(any('"""Return 25 for n=1."""' in fragment for fragment in focus.validation_files()["quiz.py"]))

    def test_no_partial_function_when_whole_symbol_exceeds_budget(self):
        source = {"files": {"quiz.py": 'def score():\n    return ' + repr('"' * 1000) + '\n'}, "notes": []}
        focus = FocusedContext(source, changed(), {"findings": []}, budget=200)
        self.assertEqual(focus.candidates, [])
        self.assertEqual(focus.fragments, [])
        self.assertTrue(focus.notes)

    def test_known_context_requests_add_only_named_symbols(self):
        from testcase import ContextRequest
        source = {"files": {"quiz.py": "def score():\n    return 1\ndef policy():\n    return 25\n"
                             "def unrelated():\n    return 999\n"}, "notes": []}
        focus = FocusedContext(source, changed(), {"findings": []})
        self.assertTrue(focus.expand([ContextRequest(path="quiz.py", symbol="policy")]))
        self.assertIn("def policy", json.dumps(focus.fragments))
        self.assertNotIn("def unrelated", json.dumps(focus.fragments))
        self.assertFalse(focus.expand([ContextRequest(path="../../secret.py", symbol="secret")]))

    def test_description_selection_preserves_relevant_whole_contract_paragraph(self):
        contract = "score(1) must return 25.\nThis is a complete contract."
        description = "Summary.\n\n" + "irrelevant " * 1000 + "\n\n" + contract
        selected = focused_description(description, [{"path": "quiz.py", "symbol": "score"}], budget=200)
        self.assertIn(contract, selected)
        self.assertNotIn("irrelevant", selected)

    def test_module_constant_change_includes_function_that_reads_it(self):
        source = {"files": {"quiz.py": "SCALE = 100\ndef score(n):\n    return n * SCALE\n"}, "notes": []}
        focus = FocusedContext(source, changed(lines=(1,)), {"findings": []})
        self.assertEqual(focus.candidates[0]["symbol"], "SCALE")
        self.assertIn("def score", json.dumps(focus.fragments))


if __name__ == "__main__":
    unittest.main()
