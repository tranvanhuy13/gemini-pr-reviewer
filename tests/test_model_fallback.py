import json
import unittest
from unittest.mock import patch

import httpx
from google import genai
from google.genai import errors

import app
import review


class DailyQuotaDetectionTests(unittest.TestCase):
    def quota_error(self, quota_id):
        return errors.ClientError(429, {"error": {"code": 429, "details": [{
            "@type": "type.googleapis.com/google.rpc.QuotaFailure",
            "violations": [{"quotaId": quota_id}],
        }]}})

    def test_daily_quota_recognized(self):
        self.assertTrue(review.is_daily_quota_error(self.quota_error(
            "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
        )))

    def test_minute_and_unknown_429_do_not_trigger_fallback(self):
        self.assertFalse(review.is_daily_quota_error(self.quota_error(
            "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
        )))
        self.assertFalse(review.is_daily_quota_error(errors.ClientError(
            429, {"error": {"message": "Quota exceeded"}}
        )))
        self.assertFalse(review.is_daily_quota_error(self.quota_error(
            "SpendLimitPerDayPerProject"
        )))


class ModelFallbackTests(unittest.TestCase):
    def setUp(self):
        progress_patcher = patch.object(review, "ReviewProgress")
        self.progress = progress_patcher.start().return_value.__enter__.return_value
        self.addCleanup(progress_patcher.stop)
        patches = {
            "get_pr_info": {"head": {"sha": "abc"}, "title": "Test", "body": "Acceptance criteria"},
            "get_pr_files": [],
            "build_diff_payload": ("+ changed", {}),
            "post_review": {"event": "COMMENT"},
            "post_status_comment": None,
            "get_artifact_context": {"reports": [], "notes": []},
        }
        self.mocks = {}
        for name, result in patches.items():
            patcher = patch.object(review, name, return_value=result)
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)

    def run_review(self, model="gemini-4-hydrogen"):
        return review.run_pr_review(
            "owner/repo", 1, "test-token", "test-key", model,
            request_comment_id=456,
        )

    def test_daily_exhaustion_moves_down_until_review_succeeds(self):
        with patch.object(review, "call_gemini_review", side_effect=[
            review.DailyQuotaExceeded(), review.DailyQuotaExceeded(),
            review.ReviewResult(summary="OK"),
        ]) as call:
            result = self.run_review()
        self.assertEqual(
            [item.kwargs["model"] for item in call.call_args_list],
            list(review.MODEL_PRIORITY[:3]),
        )
        self.assertEqual(result["model"], "gemini-3.6-flash")
        self.mocks["post_status_comment"].assert_not_called()
        messages = [item.args[0] for item in self.progress.phase.call_args_list]
        self.assertEqual(sum("Đang chuyển xuống" in message for message in messages), 2)
        self.mocks["post_review"].assert_called_once()

    def test_all_daily_quotas_exhausted_reports_without_review(self):
        with patch.object(review, "call_gemini_review", side_effect=review.DailyQuotaExceeded) as call:
            result = self.run_review()
        self.assertEqual(result["status"], "daily_quota_exhausted")
        self.assertEqual(call.call_count, len(review.MODEL_PRIORITY))
        self.mocks["post_review"].assert_not_called()

    def test_auth_and_unknown_quota_errors_do_not_switch(self):
        for reason, code in [("authentication_error", 401), ("access_denied", 403), ("rate_limited", 429)]:
            with self.subTest(reason=reason), patch.object(
                review, "call_gemini_review",
                side_effect=review.ModelUnavailable("gemini-4-hydrogen", reason, code),
            ) as call:
                result = self.run_review()
                self.assertEqual(result["reason"], reason)
                call.assert_called_once()
                self.assertIn(str(code), result["message"])
        self.mocks["post_review"].assert_not_called()

    def test_503_and_504_switch_down_and_report_reason(self):
        with patch.object(review, "call_gemini_review", side_effect=[
            review.ModelUnavailable("gemini-4-hydrogen", "overloaded", 503),
            review.ModelUnavailable("gemini-3.8-flash", "timeout", 504),
            review.ReviewResult(summary="OK"),
        ]) as call:
            result = self.run_review()
        self.assertEqual(result["model"], "gemini-3.6-flash")
        self.assertEqual([item.kwargs["model"] for item in call.call_args_list], list(review.MODEL_PRIORITY[:3]))
        self.mocks["post_status_comment"].assert_not_called()
        messages = [item.args[0] for item in self.progress.phase.call_args_list
                    if "đang chuyển xuống" in item.args[0]]
        self.assertIn("503", messages[0])
        self.assertIn("gemini-3.8-flash", messages[0])
        self.assertIn("504", messages[1])

    def test_timeout_chain_updates_one_comment_and_preserves_terminal_reason(self):
        from review_progress import ReviewProgress

        with patch.object(review, "ReviewProgress", ReviewProgress), patch(
            "review_progress.requests.post"
        ) as post, patch("review_progress.requests.patch") as update:
            post.return_value.json.return_value = {"id": 99}
            with patch.object(review, "call_gemini_review", side_effect=[
                review.ModelUnavailable(model, "timeout", 504) for model in review.MODEL_PRIORITY
            ]):
                result = self.run_review()
        self.assertEqual(result["status"], "unavailable")
        post.assert_called_once()
        self.mocks["post_status_comment"].assert_not_called()
        for call in update.call_args_list:
            self.assertTrue(call.args[0].endswith("/99"))
        terminal = update.call_args.kwargs["json"]["body"]
        self.assertIn("HTTP 504", terminal)
        self.assertIn(review.MODEL_PRIORITY[-1], terminal)
        self.assertNotIn("<img", terminal)
        self.assertNotIn("đang chuyển xuống", terminal)

    def test_all_overloaded_models_stop_without_posting_review(self):
        with patch.object(review, "call_gemini_review", side_effect=[
            review.ModelUnavailable(model, "overloaded", 503) for model in review.MODEL_PRIORITY
        ]) as call:
            result = self.run_review()
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(call.call_count, len(review.MODEL_PRIORITY))
        self.mocks["post_review"].assert_not_called()

    def test_request_after_overload_starts_at_strongest_model(self):
        with patch.object(review, "call_gemini_review", side_effect=[
            review.ModelUnavailable("gemini-4-hydrogen", "overloaded", 503),
            review.ReviewResult(summary="Fallback"),
            review.ReviewResult(summary="Hydrogen recovered"),
        ]) as call:
            self.run_review()
            result = self.run_review()
        self.assertEqual(result["model"], "gemini-4-hydrogen")
        self.assertEqual([item.kwargs["model"] for item in call.call_args_list], [
            "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-4-hydrogen",
        ])

    def test_mixed_failures_are_not_reported_as_all_daily_quota(self):
        with patch.object(review, "call_gemini_review", side_effect=[
            review.ModelUnavailable("gemini-4-hydrogen", "overloaded", 503),
            *[review.DailyQuotaExceeded() for _ in review.MODEL_PRIORITY[1:]],
        ]):
            result = self.run_review()
        self.assertEqual(result["status"], "unavailable")
        self.assertNotIn("Tất cả model trong chuỗi fallback đã hết quota", result["message"])

    def test_budget_exhaustion_stops_before_next_model(self):
        with patch.object(review.time, "monotonic", return_value=100) as clock:
            def overloaded(**kwargs):
                clock.return_value = 101 + review.review_total_seconds()
                raise review.ModelUnavailable("gemini-4-hydrogen", "overloaded", 503)
            with patch.object(review, "call_gemini_review", side_effect=overloaded) as call:
                result = self.run_review()
        self.assertEqual(result["status"], "budget_exhausted")
        call.assert_called_once()
        self.progress.finish.assert_called_once_with(result)
        self.mocks["post_review"].assert_not_called()

    def test_long_primary_timeout_leaves_time_for_fallback(self):
        with patch.object(review, "review_total_seconds", return_value=1260), patch.object(
            review.time, "monotonic", return_value=100,
        ) as clock:
            def respond(**kwargs):
                if kwargs["model"] == review.MODEL_PRIORITY[0]:
                    clock.return_value = 700
                    raise review.ModelUnavailable(kwargs["model"], "timeout")
                self.assertGreaterEqual(kwargs["deadline"] - clock.return_value, 600)
                return review.ReviewResult(summary="Fallback")
            with patch.object(review, "call_gemini_review", side_effect=respond) as call:
                result = self.run_review()
        self.assertEqual(result["status"], "reviewed")
        self.assertEqual(result["model"], review.MODEL_PRIORITY[1])
        self.assertEqual(call.call_count, 2)

    def test_lower_starting_model_never_moves_up(self):
        with patch.object(review, "call_gemini_review", side_effect=[
            review.DailyQuotaExceeded(), review.ReviewResult(summary="OK"),
        ]) as call:
            self.run_review("gemini-3.5-flash-lite")
        self.assertEqual([item.kwargs["model"] for item in call.call_args_list],
                         list(review.MODEL_PRIORITY[-2:]))

    def test_unknown_model_is_rejected_before_gemini(self):
        with patch.object(review, "call_gemini_review") as call:
            result = self.run_review("unknown-model")
        self.assertEqual(result["reason"], "cost_guard")
        call.assert_not_called()

    def test_invalid_response_falls_back_without_posting_partial_review(self):
        for reason in ("invalid_response", "incomplete_response"):
            with self.subTest(reason=reason), patch.object(review, "call_gemini_review", side_effect=[
                review.ModelUnavailable(review.MODEL_PRIORITY[0], reason),
                review.ReviewResult(summary="Complete review"),
            ]) as call:
                result = self.run_review()
            self.assertEqual(result["model"], review.MODEL_PRIORITY[1])
            self.assertEqual(call.call_count, 2)
        self.assertEqual(self.mocks["post_review"].call_count, 2)

    def test_all_invalid_responses_leave_reason_and_do_not_post_review(self):
        with patch.object(review, "call_gemini_review", side_effect=[
            review.ModelUnavailable(model, "invalid_response") for model in review.MODEL_PRIORITY
        ]):
            result = self.run_review()
        self.assertEqual(result["reason"], "invalid_response")
        self.assertIn("JSON", result["message"])
        self.assertNotIn("timeout cục bộ", result["message"])
        self.mocks["post_review"].assert_not_called()

    def test_unterminated_sdk_response_reaches_next_model_and_posts_only_complete_review(self):
        original_client = genai.Client
        requests_sent = []

        def respond(request):
            requests_sent.append(request)
            text = ('{"summary": "unfinished' if len(requests_sent) == 1 else
                    json.dumps({"summary": "Complete review", "comments": []}))
            return httpx.Response(200, json={"candidates": [{
                "content": {"role": "model", "parts": [{"text": text}]}, "finishReason": "STOP",
            }]})

        def client(**kwargs):
            kwargs["http_options"].httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return original_client(**kwargs)

        with patch.object(review.genai, "Client", side_effect=client), self.assertLogs(
            "review", level="WARNING",
        ) as logs:
            result = self.run_review()
        self.assertEqual(result["model"], review.MODEL_PRIORITY[1])
        self.assertEqual(len(requests_sent), 2)
        self.assertIn(review.MODEL_PRIORITY[0], str(requests_sent[0].url))
        self.assertIn(review.MODEL_PRIORITY[1], str(requests_sent[1].url))
        self.mocks["post_review"].assert_called_once()
        posted_review = self.mocks["post_review"].call_args.args[4]
        self.assertIn("Complete review", posted_review.summary)
        self.assertNotIn("unfinished", posted_review.summary)
        self.assertTrue(any("invalid_response" in line for line in logs.output))

    def test_next_request_returns_to_strongest_model(self):
        with patch.object(review, "call_gemini_review", side_effect=[
            review.DailyQuotaExceeded(), review.ReviewResult(summary="Fallback"),
            review.ReviewResult(summary="Quota restored"),
        ]) as call:
            first = self.run_review()
            second = self.run_review()
        self.assertEqual(first["model"], "gemini-3.8-flash")
        self.assertEqual(second["model"], "gemini-4-hydrogen")
        self.assertEqual([item.kwargs["model"] for item in call.call_args_list], [
            "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-4-hydrogen",
        ])

    def test_context_is_collected_once_and_reused_on_fallback(self):
        context = {"reports": [{"text": "A failing test"}], "notes": []}
        self.mocks["get_artifact_context"].return_value = context
        with patch.object(review, "call_gemini_review", side_effect=[
            review.DailyQuotaExceeded(), review.ReviewResult(summary="OK"),
        ]) as call:
            self.run_review()
        self.mocks["get_artifact_context"].assert_called_once()
        for attempt in call.call_args_list:
            self.assertEqual(attempt.kwargs["pr_body"], "Acceptance criteria")
            self.assertEqual(attempt.kwargs["artifact_context"], context)


class StatusCommentTests(unittest.TestCase):
    def test_status_reply_links_original_comment(self):
        with patch.object(review.requests, "post") as post:
            review.post_status_comment("owner/repo", 1, {}, "Model overloaded", 456)
        self.assertEqual(post.call_args.args[0],
                         "https://api.github.com/repos/owner/repo/issues/1/comments")
        body = post.call_args.kwargs["json"]["body"]
        self.assertIn("Gwen", body)
        self.assertIn("https://github.com/owner/repo/pull/1#issuecomment-456", body)
        self.assertIn("Model overloaded", body)
        post.return_value.raise_for_status.assert_called_once()

    def test_status_comment_returns_created_id_for_cleanup(self):
        with patch.object(review.requests, "post") as post:
            post.return_value.json.return_value = {"id": 123}
            comment_id = review.post_status_comment("owner/repo", 1, {}, "Status", 456)
        self.assertEqual(comment_id, 123)


if __name__ == "__main__":
    unittest.main()
