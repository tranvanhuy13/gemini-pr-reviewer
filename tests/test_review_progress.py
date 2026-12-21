import unittest
from unittest.mock import MagicMock, patch

import requests

import app
import review
from review_progress import ANIMATION_URL, ReviewProgress


class ReviewProgressTests(unittest.TestCase):
    def setUp(self):
        post = patch("review_progress.requests.post")
        update = patch("review_progress.requests.patch")
        self.post = post.start()
        self.update = update.start()
        self.addCleanup(post.stop)
        self.addCleanup(update.stop)
        self.post.return_value.json.return_value = {"id": 99}

    def progress(self):
        return ReviewProgress("owner/repo", 1, {}, "gemini-4-hydrogen", 456)

    def test_one_comment_created_then_updated_without_new_comments(self):
        with self.progress() as progress:
            progress.phase("Reading artifacts")
            progress.phase("Waiting for Gemini")
            progress.finish({"status": "reviewed", "model": "gemini-4-hydrogen"})
        self.post.assert_called_once()
        initial = self.post.call_args.kwargs["json"]["body"]
        self.assertIn(ANIMATION_URL, initial)
        self.assertIn("Đang tải", initial)
        self.assertIn("#issuecomment-456", initial)
        self.assertEqual(self.update.call_count, 3)
        for update in self.update.call_args_list:
            self.assertEqual(update.args[0], "https://api.github.com/repos/owner/repo/issues/comments/99")
        terminal = self.update.call_args.kwargs["json"]["body"]
        self.assertNotIn(ANIMATION_URL, terminal)
        self.assertIn("Review hoàn tất", terminal)

    def test_failure_removes_loading_and_preserves_exception(self):
        with self.assertRaises(RuntimeError):
            with self.progress():
                raise RuntimeError("private error")
        terminal = self.update.call_args.kwargs["json"]["body"]
        self.assertNotIn(ANIMATION_URL, terminal)
        self.assertNotIn("private error", terminal)
        self.assertIn("đã dừng", terminal)

    def test_every_terminal_status_removes_loading(self):
        for status in ["skipped", "unavailable", "daily_quota_exhausted", "budget_exhausted"]:
            with self.subTest(status=status), self.progress() as progress:
                progress.finish({"status": status})
            self.assertNotIn(ANIMATION_URL, self.update.call_args.kwargs["json"]["body"])

    def test_progress_api_failure_does_not_block_work(self):
        self.post.side_effect = requests.HTTPError("403")
        with self.progress() as progress:
            progress.phase("Still reviewing")
            progress.finish({"status": "reviewed"})
        self.update.assert_not_called()

    def test_patch_failure_does_not_fail_review(self):
        self.update.side_effect = requests.HTTPError("503")
        with self.progress() as progress:
            progress.finish({"status": "reviewed"})

    def test_parallel_jobs_only_edit_their_own_comment(self):
        self.post.return_value.json.side_effect = [{"id": 99}, {"id": 100}]
        with self.progress() as first, self.progress() as second:
            second.finish({"status": "unavailable"})
            first.finish({"status": "reviewed"})
        self.assertTrue(self.update.call_args_list[0].args[0].endswith("/100"))
        self.assertTrue(self.update.call_args_list[1].args[0].endswith("/99"))


class ProgressIntegrationTests(unittest.TestCase):
    def test_loading_starts_before_work_and_finishes_after_result(self):
        events = []
        progress = MagicMock()
        progress.__enter__.side_effect = lambda: events.append("start") or progress
        progress.finish.side_effect = lambda result: events.append("finish")
        with patch.object(review, "ReviewProgress", return_value=progress), patch.object(
            review, "_run_pr_review", side_effect=lambda *args: events.append("work") or {"status": "reviewed"}
        ):
            review.run_pr_review("owner/repo", 1, "token", "key")
        self.assertEqual(events, ["start", "work", "finish"])


if __name__ == "__main__":
    unittest.main()
