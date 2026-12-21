import unittest
from unittest.mock import patch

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
        self.assertEqual(self.mocks["post_status_comment"].call_count, 2)
        self.assertEqual(self.mocks["post_status_comment"].call_args.args[-1], 456)
        self.mocks["post_review"].assert_called_once()

    def test_all_daily_quotas_exhausted_reports_without_review(self):
        with patch.object(review, "call_gemini_review", side_effect=review.DailyQuotaExceeded) as call:
            result = self.run_review()
        self.assertEqual(result["status"], "daily_quota_exhausted")
        self.assertEqual(call.call_count, len(review.MODEL_PRIORITY))
        self.mocks["post_review"].assert_not_called()

    def test_unavailable_model_replies_without_switching(self):
        for reason, code in [("overloaded", 503), ("timeout", 504), ("rate_limited", 429)]:
            with self.subTest(reason=reason), patch.object(
                review, "call_gemini_review",
                side_effect=review.ModelUnavailable("gemini-4-hydrogen", reason, code),
            ) as call:
                result = self.run_review()
                self.assertEqual(result["reason"], reason)
                call.assert_called_once()
                self.assertIn(str(code), self.mocks["post_status_comment"].call_args.args[3])
        self.mocks["post_review"].assert_not_called()

    def test_lower_starting_model_never_moves_up(self):
        with patch.object(review, "call_gemini_review", side_effect=[
            review.DailyQuotaExceeded(), review.ReviewResult(summary="OK"),
        ]) as call:
            self.run_review("gemini-3.5-flash-lite")
        self.assertEqual([item.kwargs["model"] for item in call.call_args_list],
                         list(review.MODEL_PRIORITY[-2:]))

    def test_unknown_model_is_rejected_before_gemini(self):
        with patch.object(review, "call_gemini_review") as call:
            with self.assertRaises(ValueError):
                self.run_review("unknown-model")
        call.assert_not_called()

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
        self.assertIn("huy reviewer", body)
        self.assertIn("https://github.com/owner/repo/pull/1#issuecomment-456", body)
        self.assertIn("Model overloaded", body)
        post.return_value.raise_for_status.assert_called_once()


if __name__ == "__main__":
    unittest.main()
