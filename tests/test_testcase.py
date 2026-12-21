import base64
import json
import time
import unittest
from unittest.mock import MagicMock, patch

import requests
from pydantic import ValidationError

import app
import testcase as tc
import testcase_context as context

SHA = "a" * 40
PR = {"head": {"sha": SHA, "repo": {"id": 10, "full_name": "owner/repo"}},
      "title": "Reject invalid size", "body": "Zero size must raise ValueError."}
SOURCE = {"files": {"pagination.py": "def paginate(size):\n    return 10 / size\n"}, "notes": []}
ARTIFACTS = {"reports": [], "notes": ["No CI reports"]}
HUNKS = {"pagination.py": [{1, 2}]}


def proposal(**updates):
    return tc.TestProposal(**{
        "path": "pagination.py", "line": 2, "explanation": "Zero causes division by zero",
        "expected": "ValueError", "contract_source": "pr_description",
        "contract_excerpt": PR["body"], "framework": "unittest",
        "test_path": "tests/test_gwen_zero.py",
        "test_code": "import unittest\nfrom pagination import paginate\n"
                     "class ZeroTest(unittest.TestCase):\n"
                     "    def test_zero(self):\n"
                     "        with self.assertRaises(ValueError):\n            paginate(0)\n",
        **updates,
    })


class ProposalTests(unittest.TestCase):
    def test_prompt_budget_includes_json_escaping(self):
        payload = {"diff": '"' * 20_000, "source_context": {
            "files": {"file.py": '"' * 60_000}, "notes": []}}
        prompt = tc.bounded_prompt(payload)
        self.assertLess(len(prompt) + len(tc.SYSTEM_PROMPT), 110_000)
        self.assertTrue(payload["diff_truncated"])

    def validate(self, tests):
        return tc.validate_proposals(tc.TestcaseResult(tests=tests), SOURCE["files"], PR["body"], HUNKS)

    def test_valid_test_is_a_proposal_and_command_runs_class_tests(self):
        result = self.validate([proposal()])
        body = tc.format_result(result, SHA, "model", ARTIFACTS, [])
        self.assertEqual(len(result.tests), 1)
        self.assertIn("chưa chạy", body)
        self.assertIn("python -m unittest discover -s tests -p test_gwen_zero.py", body)
        self.assertIn(SHA, body)

    def test_unverifiable_contract_and_invalid_source_are_filtered(self):
        for changes in ({"contract_excerpt": "Invented requirement"},
                        {"contract_source": "missing.md"}, {"line": 99},
                        {"path": "../pagination.py"}, {"test_code": "syntax error!"},
                        {"test_code": "import unittest\ndef test_fake():\n    assert False"}):
            with self.subTest(changes=changes):
                result = self.validate([proposal(**changes)])
                self.assertEqual(result.tests, [])
                self.assertTrue(result.limitations)

    def test_duplicate_test_paths_are_filtered(self):
        self.assertEqual(len(self.validate([proposal(), proposal()]).tests), 1)

    def test_model_cannot_supply_execution_status_or_shell_command(self):
        for key in ("status", "command"):
            with self.assertRaises(ValidationError):
                proposal(**{key: "passed"})

    def test_line_must_still_be_positive(self):
        for line in (0, -1):
            with self.assertRaises(ValidationError):
                proposal(line=line)

    def test_file_contract_must_be_exact_excerpt(self):
        item = proposal(contract_source="pagination.py", contract_excerpt="def paginate(size):")
        self.assertEqual(len(self.validate([item]).tests), 1)

    def test_output_is_bounded_and_model_text_cannot_escape_code_fence(self):
        code = proposal().test_code + '\n# ```\n# @someone\n'
        item = proposal(test_code=code, explanation="<script>@someone</script>")
        body = tc.format_result(self.validate([item]), SHA, "model", ARTIFACTS, [], stale=True)
        self.assertIn("````python", body)
        self.assertIn("&lt;script&gt;＠someone", body)
        self.assertIn("stale", body)
        self.assertLess(len(body), 60_000)


class TestcaseIntegrationTests(unittest.TestCase):
    def test_testcase_failure_comment_has_no_review_label(self):
        with patch.dict(app.github_app.os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            app.github_app, "_get_installation_token", return_value="token"
        ), patch.object(app.github_app, "run_pr_testcase", side_effect=RuntimeError("test failure")), patch(
            "review.requests.post"
        ) as post:
            app.github_app._handle_testcase_job("owner/repo", 1, 10, 456)
        body = post.call_args.kwargs["json"]["body"]
        self.assertIn("trạng thái testcase", body)
        self.assertIn("yêu cầu testcase", body)
        self.assertNotIn("review", body)

    def test_background_handler_uses_installation_credentials_and_testcase_runner(self):
        with patch.dict(app.github_app.os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            app.github_app, "_get_installation_token", return_value="token"
        ) as token, patch.object(app.github_app, "run_pr_testcase") as run:
            app.github_app._handle_testcase_job("owner/repo", 1, 10, 456)
        token.assert_called_once_with(10)
        run.assert_called_once_with("owner/repo", 1, "token", "test-key", app.github_app.GEMINI_MODEL, 456)

    def run_job(self, model_effect=None, stale=False):
        progress = MagicMock()
        current = {**PR, "head": {**PR["head"], "sha": "b" * 40}} if stale else PR
        model_effect = model_effect or [tc.TestcaseResult(tests=[proposal()])]
        with patch.object(tc, "get_pr_info", side_effect=[PR, current]), patch.object(
            tc, "get_pr_files", return_value=[]
        ), patch.object(tc, "build_diff_payload", return_value=("diff", HUNKS)), patch.object(
            tc, "get_source_context", return_value=SOURCE
        ), patch.object(tc, "get_artifact_context", return_value=ARTIFACTS), patch.object(
            tc, "call_gemini_json", side_effect=model_effect
        ) as model, patch.object(tc.requests, "post") as post:
            outcome = tc._run("owner/repo", 1, {}, "key", tc.DEFAULT_GEMINI_MODEL,
                              7, progress, time.monotonic() + 100)
        return outcome, model, post

    def test_ci_and_source_are_sent_and_only_issue_comment_is_posted(self):
        outcome, model, post = self.run_job()
        payload = json.loads(model.call_args.args[1])
        self.assertEqual(payload["source_context"], SOURCE)
        self.assertEqual(payload["artifact_context"], ARTIFACTS)
        self.assertEqual(outcome["test_count"], 1)
        self.assertTrue(post.call_args.args[0].endswith("/issues/1/comments"))
        self.assertNotIn("event", post.call_args.kwargs["json"])

    def test_commit_change_marks_output_stale(self):
        outcome, _, post = self.run_job(stale=True)
        self.assertTrue(outcome["stale"])
        self.assertIn("stale", post.call_args.kwargs["json"]["body"])

    def test_daily_quota_and_transient_errors_fallback(self):
        for error in (tc.DailyQuotaExceeded("quota"), tc.ModelUnavailable("model", "overloaded", 503)):
            outcome, model, _ = self.run_job([error, tc.TestcaseResult()])
            self.assertEqual(model.call_count, 2)
            self.assertEqual(outcome["model"], tc.MODEL_PRIORITY[1])

    def test_authentication_error_does_not_fallback(self):
        with self.assertRaises(tc.ModelUnavailable):
            self.run_job([tc.ModelUnavailable("model", "authentication_error", 401)])

    def test_empty_model_results_do_not_claim_no_bugs(self):
        _, _, post = self.run_job([tc.TestcaseResult(limitations=["Missing fixture"])])
        body = post.call_args.kwargs["json"]["body"]
        self.assertIn("Chưa đủ cơ sở", body)
        self.assertIn("Missing fixture", body)

    def test_progress_cleanup_only_after_successful_result_post(self):
        progress = MagicMock()
        progress.__enter__.return_value = progress
        with patch.object(tc, "ReviewProgress", return_value=progress), patch.object(
            tc, "_run", side_effect=requests.HTTPError("failed to post")
        ):
            with self.assertRaises(requests.HTTPError):
                tc.run_pr_testcase("owner/repo", 1, "token", "key")
        progress.finish.assert_not_called()


class SourceContextTests(unittest.TestCase):
    def response(self, data):
        response = MagicMock(status_code=200)
        response.__enter__.return_value = response
        response.iter_content.return_value = [json.dumps(data).encode()]
        return response

    def test_files_are_pinned_to_head_repository_and_sha(self):
        file = {"type": "file", "size": 10, "encoding": "base64",
                "content": base64.b64encode(b"def f(): pass").decode()}
        with patch.object(context.requests, "get", side_effect=[self.response([]), self.response(file)]) as get:
            with patch.object(context, "MAX_FILES", 1):
                result = context.get_source_context(PR, [{"filename": "pagination.py"}], {}, time.monotonic() + 30)
        self.assertIn("pagination.py", result["files"])
        for call in get.call_args_list:
            self.assertIn("repos/owner/repo/contents/", call.args[0])
            self.assertEqual(call.kwargs["params"], {"ref": SHA})
            self.assertFalse(call.kwargs["allow_redirects"])

    def test_unsafe_paths_and_symlinks_are_skipped(self):
        with patch.object(context.requests, "get", side_effect=[self.response([]), self.response({
            "type": "symlink", "target": "outside", "content": ""
        })]) as get, patch.object(context, "MAX_FILES", 1):
            result = context.get_source_context(PR, [{"filename": "../bad.py"},
                                                      {"filename": "link.py"}], {}, time.monotonic() + 30)
        self.assertEqual(result["files"], {})
        self.assertEqual(get.call_count, 2)

    def test_no_access_or_missing_fork_degrades_without_running_anything(self):
        with patch.object(context.requests, "get", side_effect=requests.HTTPError("403")):
            result = context.get_source_context(PR, [], {}, time.monotonic() + 30)
        self.assertEqual(result["files"], {})
        self.assertTrue(result["notes"])


if __name__ == "__main__":
    unittest.main()
