import unittest
from unittest.mock import MagicMock, patch

import requests

import app
import review


class ReviewOutputTests(unittest.TestCase):
    def setUp(self):
        self.suggestion = (
            "Avoid shared mutable defaults.\n\n```suggestion\n"
            "def add_quiz_answer(answer, collected=None):\n"
            "    if collected is None:\n"
            "        collected = []\n"
            "    collected.append(answer)\n"
            "    return collected\n```"
        )
        self.comment = review.ReviewComment(
            path="quiz_utils_test.py", start_line=1, line=3,
            body=self.suggestion, severity="BLOCKER",
        )

    def submit(self, comments, responses=None):
        response = MagicMock(status_code=200)
        with patch.object(review.requests, "post", side_effect=responses or [response]) as post:
            result = review.post_review(
                "owner/repo", 1, "commit-sha", {},
                review.ReviewResult(summary="Review summary", comments=comments),
                {"quiz_utils_test.py": [{1, 2, 3}]},
            )
        return result, post

    def test_blocker_creates_native_review_with_multiline_commit_suggestion(self):
        result, post = self.submit([self.comment])
        self.assertEqual(post.call_args.args[0], "https://api.github.com/repos/owner/repo/pulls/1/reviews")
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["commit_id"], "commit-sha")
        self.assertEqual(payload["event"], "REQUEST_CHANGES")
        self.assertIn("### 🤖 Gemini Code Review", payload["body"])
        self.assertIn("Review summary", payload["body"])
        inline = payload["comments"][0]
        self.assertEqual((inline["path"], inline["start_line"], inline["line"]),
                         ("quiz_utils_test.py", 1, 3))
        self.assertEqual((inline["side"], inline["start_side"]), ("RIGHT", "RIGHT"))
        self.assertEqual(inline["body"], "**[BLOCKER]** " + self.suggestion)
        self.assertEqual(result["inline_comments"], 1)

    def test_suggestion_only_approves_with_inline_suggestion(self):
        self.comment.severity = "SUGGESTION"
        _, post = self.submit([self.comment])
        self.assertEqual(post.call_args.kwargs["json"]["event"], "APPROVE")
        self.assertIn("```suggestion", post.call_args.kwargs["json"]["comments"][0]["body"])

    def test_no_findings_approves_with_merge_ready_comment(self):
        result, post = self.submit([])
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["event"], "APPROVE")
        self.assertEqual(payload["comments"], [])
        self.assertIn("Gemini Code Review", payload["body"])
        self.assertIn("Review summary", payload["body"])
        self.assertIn("✅ Approve — Sẵn sàng để merge", payload["body"])
        self.assertIn("kiểm tra CI", payload["body"])
        self.assertEqual(result["event"], "APPROVE")

    def test_approval_survives_rejected_inline_positions(self):
        self.comment.severity = "SUGGESTION"
        rejected = MagicMock(status_code=422, text="Invalid position")
        accepted = MagicMock(status_code=200)
        result, post = self.submit([self.comment], [rejected, accepted])
        self.assertEqual(post.call_count, 2)
        for call in post.call_args_list:
            self.assertEqual(call.kwargs["json"]["event"], "APPROVE")
            self.assertIn("✅ Approve — Sẵn sàng để merge", call.kwargs["json"]["body"])
        self.assertIn(self.suggestion, post.call_args.kwargs["json"]["body"])
        self.assertEqual(result["event"], "APPROVE")

    def test_rejected_inline_positions_keep_summary_and_suggestion(self):
        rejected = MagicMock(status_code=422, text="Invalid position")
        accepted = MagicMock(status_code=200)
        _, post = self.submit([self.comment], [rejected, accepted])
        self.assertEqual(post.call_count, 2)
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["event"], "REQUEST_CHANGES")
        self.assertIn("Gemini Code Review", payload["body"])
        self.assertIn(self.suggestion, payload["body"])

    def test_reaction_targets_own_review_and_matches_blocker_status(self):
        for severity, expected in ((None, "HOORAY"), ("SUGGESTION", "HOORAY"), ("BLOCKER", "CONFUSED")):
            with self.subTest(severity=severity):
                if severity:
                    self.comment.severity = severity
                posted = MagicMock(status_code=201)
                posted.json.return_value = {"node_id": "PRR_posted_review"}
                reacted = MagicMock(status_code=200)
                reacted.json.return_value = {"data": {"addReaction": {"reaction": {"content": expected}}}}
                result, post = self.submit([self.comment] if severity else [], [posted, reacted])
                self.assertEqual(post.call_count, 2)
                self.assertEqual(post.call_args.args[0], "https://api.github.com/graphql")
                self.assertEqual(post.call_args.kwargs["json"]["variables"]["input"], {
                    "subjectId": "PRR_posted_review", "content": expected,
                })
                self.assertEqual(post.call_args.kwargs["timeout"], 5)
                self.assertEqual(result["event"], "REQUEST_CHANGES" if severity == "BLOCKER" else "APPROVE")

    def test_reaction_uses_review_returned_after_inline_fallback(self):
        rejected = MagicMock(status_code=422, text="Invalid position")
        posted = MagicMock(status_code=201)
        posted.json.return_value = {"node_id": "PRR_fallback_review"}
        reacted = MagicMock(status_code=200)
        reacted.json.return_value = {"data": {"addReaction": {"reaction": {"content": "CONFUSED"}}}}
        result, post = self.submit([self.comment], [rejected, posted, reacted])
        self.assertEqual(post.call_count, 3)
        self.assertEqual(post.call_args.kwargs["json"]["variables"]["input"]["subjectId"], "PRR_fallback_review")
        self.assertEqual(result["event"], "REQUEST_CHANGES")

    def test_reaction_failure_does_not_retry_or_invalidate_posted_review(self):
        for failure in (requests.Timeout("timeout"), requests.HTTPError("403"),
                        {"errors": [{"message": "forbidden"}]}, {"data": None}):
            with self.subTest(failure=failure):
                posted = MagicMock(status_code=201)
                posted.json.return_value = {"node_id": "PRR_posted_review"}
                reacted = MagicMock(status_code=200)
                reacted.json.return_value = failure
                result, post = self.submit([], [posted, failure if isinstance(failure, Exception) else reacted])
                self.assertEqual(result["event"], "APPROVE")
                self.assertEqual(post.call_count, 2)

    def test_failed_review_post_never_reacts(self):
        rejected = MagicMock(status_code=403)
        rejected.raise_for_status.side_effect = requests.HTTPError("403")
        with patch.object(review.requests, "post", return_value=rejected) as post:
            with self.assertRaises(requests.HTTPError):
                review.post_review("owner/repo", 1, "sha", {}, review.ReviewResult(), {})
        post.assert_called_once()

    def test_expired_budget_skips_reaction_after_review_is_posted(self):
        posted = MagicMock(status_code=201)
        posted.json.return_value = {"node_id": "PRR_posted_review"}
        with patch.object(review.requests, "post", return_value=posted) as post, patch.object(
            review.time, "monotonic", side_effect=[100, 106],
        ):
            result = review.post_review("owner/repo", 1, "sha", {}, review.ReviewResult(), {}, deadline=105)
        self.assertEqual(result["event"], "APPROVE")
        post.assert_called_once()


if __name__ == "__main__":
    unittest.main()
