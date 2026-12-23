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

    def test_contract_cannot_be_invented_across_omitted_source_or_description(self):
        item = proposal(contract_source="pagination.py", contract_excerpt="first\nlast")
        result = tc.validate_proposals(tc.TestcaseResult(tests=[item]),
                                      {"pagination.py": ["first", "last"]}, PR["body"], HUNKS)
        self.assertEqual(result.tests, [])
        item = proposal(contract_excerpt="first\n\nlast")
        result = tc.validate_proposals(tc.TestcaseResult(tests=[item]), SOURCE["files"],
                                      "first\n\nlast", HUNKS, original_description="first\n\nomitted\n\nlast")
        self.assertEqual(result.tests, [])

    def test_output_is_bounded_and_model_text_cannot_escape_code_fence(self):
        code = proposal().test_code + '\n# ```\n# @someone\n'
        item = proposal(test_code=code, explanation="<script>@someone</script>")
        body = tc.format_result(self.validate([item]), SHA, "model", ARTIFACTS, [], stale=True)
        self.assertIn("````python", body)
        self.assertIn("&lt;script&gt;＠someone", body)
        self.assertIn("stale", body)
        self.assertLess(len(body), 60_000)


class TestcaseIntegrationTests(unittest.TestCase):
    def setUp(self):
        reaction = patch.object(app.github_app, "_react_to_mention")
        reaction.start()
        self.addCleanup(reaction.stop)
        settings = patch.object(tc, "get_project_settings", return_value=dict(context.DEFAULT_PROJECT))
        settings.start()
        self.addCleanup(settings.stop)
        sleep = patch.object(tc.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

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
        run.assert_called_once_with("owner/repo", 1, "token", "test-key", app.github_app.GEMINI_TESTCASE_MODEL, 456)

    def run_job(self, model_effect=None, stale=False, artifacts=None, source=None, project=None, files=None):
        progress = MagicMock()
        current = {**PR, "head": {**PR["head"], "sha": "b" * 40}} if stale else PR
        model_effect = model_effect or [tc.TestcaseResult(tests=[proposal()])]
        with patch.object(tc, "get_pr_info", side_effect=[PR, current]), patch.object(
            tc, "get_pr_files", return_value=files if files is not None else [{"filename": "pagination.py", "status": "modified",
                "patch": "@@ -1,2 +1,2 @@\n def paginate(size):\n-    return 10\n+    return 10 / size"}]
        ), patch.object(
            tc, "get_source_context", return_value=source if source is not None else SOURCE
        ), patch.object(tc, "get_artifact_context", return_value=artifacts if artifacts is not None else ARTIFACTS), patch.object(
            tc, "call_gemini_json", side_effect=model_effect
        ) as model, patch.object(tc.requests, "post") as post, patch.object(
            tc, "get_project_settings", return_value=project or dict(context.DEFAULT_PROJECT)
        ):
            outcome = tc._run("owner/repo", 1, {}, "key", tc.DEFAULT_TESTCASE_MODEL,
                              7, progress, time.monotonic() + 100)
        post.assert_not_called()
        return outcome, model, progress

    def test_monorepo_config_reaches_prompt_validation_and_final_comment(self):
        project = context.validate_project_settings({"testcase": {"working_directory": "django-backend"}})
        path = "django-backend/quiz/pagination.py"
        source = {"files": {path: SOURCE["files"]["pagination.py"]}, "notes": []}
        item = proposal(path=path, test_code=proposal().test_code.replace("from pagination", "from quiz.pagination"))
        files = [{"filename": path, "status": "added", "patch": "@@ -0,0 +1,2 @@\n+def paginate(size):\n+    return 10 / size"}]
        outcome, model, progress = self.run_job([tc.TestcaseResult(tests=[item])], project=project, source=source, files=files)
        self.assertEqual(outcome["status"], "testcase_generated")
        self.assertEqual(json.loads(model.call_args.args[1])["project_paths"], project)
        self.assertIn("django-backend/tests/test_gwen_zero.py", progress.publish.call_args.args[0])
        self.assertIn("Từ thư mục `django-backend`", progress.publish.call_args.args[0])

    def test_empty_and_rejected_proposals_have_distinct_outcomes(self):
        outcome, _, _ = self.run_job([tc.TestcaseResult()])
        self.assertEqual(outcome["status"], "no_proposals")
        outcome, _, _ = self.run_job([tc.TestcaseResult(tests=[proposal(contract_excerpt="invented")])])
        self.assertEqual(outcome["status"], "validation_rejected")

    def test_enrichment_failure_is_not_published_as_missing_context(self):
        source = {"files": {"pagination.py": SOURCE["files"]["pagination.py"] + "\ndef policy():\n    return 25\n"}, "notes": []}
        request = tc.TestcaseResult(context_requests=[tc.ContextRequest(path="pagination.py", symbol="policy")])
        with self.assertRaises(tc.ModelUnavailable):
            self.run_job([request] + [tc.ModelUnavailable("model", "overloaded", 503)] * 3, source=source)

    def test_all_changed_lines_diagnosed_by_ci_skip_generation(self):
        from test_testcase_selection import report
        outcome, model, _ = self.run_job(artifacts=report(path="pagination.py", line=2))
        model.assert_not_called()
        self.assertEqual(outcome["usage"]["model_calls"], 0)
        self.assertEqual(outcome["usage"]["excluded_static_lines"], 1)

    def test_one_context_expansion_then_minimal_test(self):
        source = {"files": {"pagination.py": SOURCE["files"]["pagination.py"] + "\ndef policy():\n    return 25\n"}, "notes": []}
        request = tc.TestcaseResult(context_requests=[tc.ContextRequest(path="pagination.py", symbol="policy")])
        outcome, model, _ = self.run_job([request, tc.TestcaseResult(tests=[proposal()])], source=source)
        self.assertEqual(model.call_count, 2)
        self.assertEqual(outcome["usage"]["context_expansions"], 1)
        self.assertEqual(outcome["test_count"], 1)
        self.assertIn("def policy", model.call_args.args[1])
        self.assertNotIn("def policy", model.call_args_list[0].args[1])

    def test_unknown_context_request_does_not_spend_another_call(self):
        request = tc.TestcaseResult(context_requests=[tc.ContextRequest(path="other.py", symbol="missing")])
        outcome, model, _ = self.run_job([request])
        self.assertEqual(model.call_count, 1)
        self.assertEqual(outcome["test_count"], 0)

    def test_fallback_is_included_in_total_call_budget(self):
        errors = [tc.DailyQuotaExceeded("quota")] * 5
        with self.assertRaises(tc.ModelUnavailable) as error:
            self.run_job(errors)
        self.assertEqual(error.exception.reason, "daily_quota_exhausted")

    def test_validation_rejection_does_not_trigger_repair_calls(self):
        outcome, model, _ = self.run_job([tc.TestcaseResult(tests=[proposal(contract_excerpt="Invented")])])
        self.assertEqual(model.call_count, 1)
        self.assertEqual(outcome["usage"]["accepted_proposals"], 0)

    def test_ci_and_source_are_sent_and_only_issue_comment_is_posted(self):
        outcome, model, progress = self.run_job()
        payload = json.loads(model.call_args.args[1])
        self.assertEqual(payload["source_context"]["fragments"][0]["text"], SOURCE["files"]["pagination.py"].rstrip())
        self.assertEqual(payload["ci_context"]["checks"], [])
        self.assertNotIn("artifact_context", payload)
        self.assertEqual(payload["candidates"][0]["changed_lines"], [2])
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
            self.assertEqual(outcome["model"], tc.TESTCASE_MODEL_PRIORITY[1])

    def test_rate_limit_switches_model_without_hidden_sdk_retries(self):
        outcome, model, _ = self.run_job([
            tc.ModelUnavailable(tc.DEFAULT_TESTCASE_MODEL, "rate_limited", 429),
            tc.TestcaseResult(tests=[proposal()]),
        ])
        self.assertEqual(outcome["test_count"], 1)
        self.assertEqual(model.call_args_list[0].args[4], tc.DEFAULT_TESTCASE_MODEL)
        self.assertEqual(model.call_args_list[1].args[4], "gemini-3.1-flash-lite")
        for call in model.call_args_list:
            self.assertEqual(call.kwargs["attempts"], 1)
            self.assertEqual(call.kwargs["timeout_ms"], 45_000)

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
    def setUp(self):
        reaction = patch.object(app.github_app, "_react_to_mention")
        reaction.start()
        self.addCleanup(reaction.stop)
        settings = patch.object(tc, "get_project_settings", return_value=dict(context.DEFAULT_PROJECT))
        settings.start()
        self.addCleanup(settings.stop)
        sleep = patch.object(tc.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def run_snapshot(self, error_status=None, model_payload=None, loading_missing=False, context_error=None,
                     usage_metadata=None, continuation=False):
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
            first_continuation = continuation and len(self.wire_requests) == 1
            return httpx.Response(200, json={"usageMetadata": usage_metadata, "candidates": [{"content": {
                "role": "model", "parts": [{"text": content}],
            }, "finishReason": "CONTINUATION" if first_continuation else "STOP",
                **({"continuationToken": "dG9rZW4="} if first_continuation else {})}]})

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

    def test_provider_token_metadata_is_reported_without_estimating_missing_usage(self):
        self.run_snapshot(usage_metadata={"promptTokenCount": 80, "candidatesTokenCount": 15,
                                          "thoughtsTokenCount": 5, "totalTokenCount": 100})
        usage = self.final_outcome["usage"]
        self.assertTrue(usage["usage_complete"])
        self.assertEqual(usage["known_total_tokens"], 100)
        self.assertEqual(usage["tokens_per_accepted_proposal"], 100)
        self.assertEqual(usage["calls"][0]["thinking_tokens"], 5)

    def test_missing_metadata_remains_explicitly_unknown(self):
        self.run_snapshot()
        usage = self.final_outcome["usage"]
        self.assertFalse(usage["usage_complete"])
        self.assertIsNone(usage["tokens_per_accepted_proposal"])

    def test_actual_http_attempts_are_bounded_across_fallback(self):
        post, update, _ = self.run_snapshot(error_status=503)
        post.assert_called_once()
        self.assertEqual(len(self.wire_requests), tc.MAX_MODEL_CALLS)
        self.assertEqual(self.final_outcome["usage"]["model_calls"], tc.MAX_MODEL_CALLS)
        self.assertFalse(self.final_outcome["usage"]["usage_complete"])
        self.assertTrue(all(call["sdk_attempt_limit"] == 1 for call in self.final_outcome["usage"]["calls"]))
        self.assertEqual(self.final_outcome["status"], "unavailable")
        body = update.call_args.kwargs["json"]["body"]
        self.assertIn("HTTP 503", body)
        self.assertNotIn("Chưa đủ cơ sở", body)
        self.assertNotIn("Test đề xuất", body)

    def test_sdk_cannot_spend_hidden_continuation_requests(self):
        post, update, _ = self.run_snapshot(continuation=True)
        post.assert_called_once()
        self.assertEqual(len(self.wire_requests), 1)
        self.assertEqual(self.final_outcome["reason"], "incomplete_response")
        self.assertIn("chưa hoàn tất", update.call_args.kwargs["json"]["body"])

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
    def test_monorepo_paths_load_local_imports_and_related_tests_at_head(self):
        project = context.validate_project_settings({"testcase": {"working_directory": "django-backend"}})
        contents = {
            "django-backend/quiz/result.py": "from quiz.policy import threshold\ndef passed(n):\n    return n > threshold\n",
            "django-backend/quiz/policy.py": "threshold = 70\n",
            "django-backend/tests/test_result.py": "from quiz.result import passed\ndef test_passed():\n    assert passed(100)\n",
        }

        def respond(url, **kwargs):
            self.assertEqual(kwargs["params"], {"ref": SHA})
            path = url.split("/contents/")[1]
            if path == "django-backend/tests":
                return self.response([{"type": "file", "path": "django-backend/tests/test_result.py", "name": "test_result.py"}])
            if path not in contents:
                response = self.response({})
                response.raise_for_status.side_effect = requests.HTTPError("404")
                return response
            raw = contents[path].encode()
            return self.response({"type": "file", "size": len(raw), "encoding": "base64",
                                  "content": base64.b64encode(raw).decode()})

        with patch.object(context.requests, "get", side_effect=respond) as get:
            source = context.get_source_context(PR, [{"filename": "django-backend/quiz/result.py",
                "testcase_lines": [3]}], {}, time.monotonic() + 30, project)
        self.assertEqual(set(source["files"]), set(contents))
        urls = [call.args[0] for call in get.call_args_list]
        self.assertFalse(any(url.endswith("/contents/quiz/policy.py") for url in urls))

    def test_monorepo_result_has_repository_path_and_working_directory(self):
        project = context.validate_project_settings({"testcase": {"working_directory": "django-backend"}})
        body = tc.format_result(tc.TestcaseResult(tests=[proposal()]), SHA, "model", ARTIFACTS, [], project=project)
        self.assertIn("`django-backend/tests/test_gwen_zero.py`", body)
        self.assertIn("Từ thư mục `django-backend`", body)
        self.assertIn("python -m unittest discover -s tests -p test_gwen_zero.py", body)
        existing = {**SOURCE["files"], "django-backend/tests/test_gwen_zero.py": "existing"}
        result = tc.validate_proposals(tc.TestcaseResult(tests=[proposal()]), existing, PR["body"], HUNKS, project=project)
        self.assertEqual(result.tests, [])

    def test_project_configuration_is_bounded_pinned_and_never_executes_commands(self):
        raw = json.dumps({"testcase": {"working_directory": "django-backend"}}).encode()
        item = {"type": "file", "size": len(raw), "encoding": "base64",
                "content": base64.b64encode(raw).decode()}
        with patch.object(context.requests, "get", return_value=self.response(item)) as get:
            project = context.get_project_settings(PR, {}, time.monotonic() + 10)
        self.assertEqual(project["source_root"], "django-backend")
        self.assertEqual(project["test_root"], "django-backend/tests")
        self.assertTrue(get.call_args.args[0].endswith("/contents/.gwen.json"))
        self.assertEqual(get.call_args.kwargs["params"], {"ref": SHA})
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        for config in ({"testcase": {"command": "run me"}}, {"testcase": []},
                       {"testcase": {"working_directory": "../escape"}},
                       {"testcase": {"source_root": "https://example.com"}},
                       {"testcase": {"working_directory": "backend", "test_root": "tests"}},
                       {"testcase": {"working_directory": "backend;whoami"}}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                context.validate_project_settings(config)
        missing = self.response({})
        missing.status_code = 404
        with patch.object(context.requests, "get", return_value=missing):
            self.assertEqual(context.get_project_settings(PR, {}, time.monotonic() + 10), context.DEFAULT_PROJECT)
        with patch.object(context.requests, "get", return_value=self.response({"type": "symlink"})):
            with self.assertRaises(context.ProjectConfigurationError):
                context.get_project_settings(PR, {}, time.monotonic() + 10)

    def test_loader_does_not_fetch_unrelated_tests_or_global_config(self):
        def respond(url, **kwargs):
            path = url.split("/contents/")[1]
            contents = {"quiz.py": "def score(n):\n    return n // 4\n",
                        "tests/test_quiz.py": "from quiz import score\ndef test_score():\n    assert score(4) == 1\n",
                        "tests/conftest.py": "def fixture():\n    return 1\n"}
            if path == "tests":
                return self.response([{"type": "file", "path": "tests/" + name, "name": name}
                                      for name in ("test_quiz.py", "test_unrelated.py", "conftest.py")])
            if path not in contents:
                response = self.response({})
                response.raise_for_status.side_effect = requests.HTTPError("404")
                return response
            content = contents[path].encode()
            return self.response({"type": "file", "size": len(content), "encoding": "base64",
                                  "content": base64.b64encode(content).decode()})
        with patch.object(context.requests, "get", side_effect=respond) as get:
            result = context.get_source_context(PR, [{"filename": "quiz.py", "testcase_lines": [2]}], {}, time.monotonic() + 30)
        urls = " ".join(call.args[0] for call in get.call_args_list)
        self.assertNotIn("test_unrelated.py", urls)
        self.assertNotIn("README.md", urls)
        self.assertNotIn("requirements.txt", urls)
        self.assertIn("tests/test_quiz.py", result["files"])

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
