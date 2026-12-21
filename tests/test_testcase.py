import base64
import json
import time
import unittest
from unittest.mock import MagicMock, patch

import requests
import httpx
from pydantic import ValidationError

import app
import testcase as tc
import testcase_context as context
import review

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
        post.assert_not_called()
        return outcome, model, progress

    def test_ci_and_source_are_sent_and_only_issue_comment_is_posted(self):
        outcome, model, progress = self.run_job()
        payload = json.loads(model.call_args.args[1])
        self.assertEqual(payload["source_context"], SOURCE)
        self.assertEqual(payload["artifact_context"], ARTIFACTS)
        self.assertEqual(outcome["test_count"], 1)
        progress.publish.assert_called_once()
        self.assertIn("Test đề xuất", progress.publish.call_args.args[0])

    def test_commit_change_marks_output_stale(self):
        outcome, _, progress = self.run_job(stale=True)
        self.assertTrue(outcome["stale"])
        self.assertIn("stale", progress.publish.call_args.args[0])

    def test_daily_quota_and_transient_errors_fallback(self):
        for error in (tc.DailyQuotaExceeded("quota"), tc.ModelUnavailable("model", "overloaded", 503)):
            outcome, model, _ = self.run_job([error, tc.TestcaseResult()])
            self.assertEqual(model.call_count, 2)
            self.assertEqual(outcome["model"], tc.MODEL_PRIORITY[1])

    def test_authentication_error_does_not_fallback(self):
        with self.assertRaises(tc.ModelUnavailable):
            self.run_job([tc.ModelUnavailable("model", "authentication_error", 401)])

    def test_empty_model_results_do_not_claim_no_bugs(self):
        _, _, progress = self.run_job([tc.TestcaseResult(limitations=["Missing fixture"])])
        body = progress.publish.call_args.args[0]
        self.assertIn("Chưa đủ cơ sở", body)
        self.assertIn("Missing fixture", body)

    def test_failure_is_reported_by_runner_without_raising_to_webhook(self):
        progress = MagicMock()
        progress.__enter__.return_value = progress
        progress.terminal_attempted = False
        with patch.object(tc, "ReviewProgress", return_value=progress), patch.object(
            tc, "_run", side_effect=requests.HTTPError("failed to post")
        ):
            outcome = tc.run_pr_testcase("owner/repo", 1, "token", "key")
        self.assertEqual(outcome["reason"], "github_error")
        progress.publish.assert_called_once()
        progress.finish.assert_not_called()


class TestcaseLifecycleTests(unittest.TestCase):
    def run_snapshot(self, error_status=None, model_payload=None, loading_missing=False, context_error=None):
        original = review.genai.Client
        self.wire_requests = []
        self.final_outcome = None

        def respond(request):
            self.wire_requests.append(request)
            wire_schema = json.loads(request.content)["generationConfig"]["responseSchema"]
            # Enforce the real API rejection that SDK-only tests missed.
            self.assertNotIn('"additional_properties"', json.dumps(wire_schema))
            self.assertNotIn('"additionalProperties"', json.dumps(wire_schema))
            if error_status:
                return httpx.Response(error_status, json={"error": {
                    "code": error_status, "status": "INVALID_ARGUMENT", "message": "Invalid response schema",
                }})
            content = model_payload if model_payload is not None else tc.TestcaseResult(tests=[proposal()]).model_dump_json()
            return httpx.Response(200, json={"candidates": [{"content": {
                "role": "model", "parts": [{"text": content}],
            }, "finishReason": "STOP"}]})

        def client(**kwargs):
            kwargs["http_options"].httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return original(**kwargs)

        real_run = tc.run_pr_testcase

        def run(*args, **kwargs):
            self.final_outcome = real_run(*args, **kwargs)
            return self.final_outcome

        posted = MagicMock(status_code=201)
        posted.json.return_value = {"id": 99}
        with patch.dict(app.github_app.os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            app.github_app, "_get_installation_token", return_value="token"
        ), patch.object(app.github_app, "run_pr_testcase", side_effect=run), patch.object(
            tc, "get_pr_info", return_value=PR, side_effect=context_error
        ), patch.object(tc, "get_pr_files", return_value=[{
            "filename": "pagination.py", "status": "added", "patch": "@@ -0,0 +1,2 @@\n+def paginate(size):\n+    return 10 / size",
        }]), patch.object(tc, "get_source_context", return_value=SOURCE), patch.object(
            tc, "get_artifact_context", return_value=ARTIFACTS
        ), patch.object(review.genai, "Client", side_effect=client), patch(
            "review_progress.requests.post", side_effect=[requests.HTTPError("No loading"), posted]
            if loading_missing else None, return_value=posted
        ) as post, patch("review_progress.requests.patch") as update, patch("review_progress.requests.delete") as delete:
            update.return_value.status_code = 200
            app.github_app._handle_testcase_job("owner/repo", 1, 10, 456)
        return post, update, delete

    def test_source_to_sdk_to_validation_to_one_result_comment(self):
        post, update, delete = self.run_snapshot()
        self.assertEqual(self.final_outcome["test_count"], 1)
        self.assertEqual(self.final_outcome["status"], "testcase_generated")
        self.assertEqual(len(self.wire_requests), 1)
        post.assert_called_once()  # The loading comment becomes the result.
        body = update.call_args.kwargs["json"]["body"]
        self.assertIn("tests/test_gwen_zero.py", body)
        self.assertIn("chưa chạy", body)
        self.assertNotIn("gwen-loading.png", body)
        self.assertTrue(update.call_args.args[0].endswith("/99"))
        delete.assert_not_called()

    def test_api_400_leaves_one_explanatory_error_comment(self):
        post, update, delete = self.run_snapshot(error_status=400)
        post.assert_called_once()
        self.assertEqual(self.final_outcome["http_status"], 400)
        self.assertEqual(len(self.wire_requests), 1)  # Schema errors must not switch models.
        body = update.call_args.kwargs["json"]["body"]
        self.assertIn("HTTP 400", body)
        self.assertNotIn("gwen-loading.png", body)
        self.assertNotIn("yêu cầu review", body)
        delete.assert_not_called()

    def test_invalid_model_json_leaves_one_error_and_no_partial_test(self):
        post, update, _ = self.run_snapshot(model_payload="{broken")
        post.assert_called_once()
        self.assertEqual(self.final_outcome["reason"], "invalid_response")
        self.assertIn("không đúng cấu trúc", update.call_args.kwargs["json"]["body"])

    def test_extra_fields_are_still_rejected_after_wire_schema_projection(self):
        post, update, _ = self.run_snapshot(model_payload='{"tests": [], "limitations": [], "status": "passed"}')
        post.assert_called_once()
        self.assertEqual(self.final_outcome["reason"], "invalid_response")
        self.assertNotIn('"status": "passed"', update.call_args.kwargs["json"]["body"])

    def test_missing_loading_uses_one_successful_result_post(self):
        post, update, _ = self.run_snapshot(loading_missing=True)
        self.assertEqual(post.call_count, 2)  # First attempt failed; only the result was created.
        self.assertEqual(self.final_outcome["test_count"], 1)
        self.assertIn("tests/test_gwen_zero.py", post.call_args.kwargs["json"]["body"])
        update.assert_not_called()

    def test_budget_exhaustion_updates_one_comment_without_a_model_call(self):
        post, update, _ = self.run_snapshot(context_error=tc.ReviewBudgetExceeded())
        post.assert_called_once()
        self.assertEqual(self.final_outcome["status"], "budget_exhausted")
        self.assertEqual(self.wire_requests, [])
        self.assertIn("hết thời gian", update.call_args.kwargs["json"]["body"])

    def test_no_candidates_still_updates_only_one_result_comment(self):
        post, update, _ = self.run_snapshot(model_payload='{"tests": [], "limitations": ["Missing contract"]}')
        post.assert_called_once()
        self.assertEqual(self.final_outcome["test_count"], 0)
        self.assertIn("Missing contract", update.call_args.kwargs["json"]["body"])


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
