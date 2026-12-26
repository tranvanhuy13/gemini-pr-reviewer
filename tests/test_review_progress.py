import unittest
from html.parser import HTMLParser
from unittest.mock import MagicMock, patch

import requests

import app
import review
from review_progress import ANIMATION_URL, ReviewProgress


class ReviewProgressTests(unittest.TestCase):
    def test_loading_updates_preserve_terminal_budget(self):
        with patch('review_progress.time.monotonic', return_value=100) as clock:
            with ReviewProgress('owner/repo', 1, {}, 'model', deadline=200) as progress:
                clock.return_value = 175
                progress.phase('Must not spend publication time')
                self.update.assert_not_called()
                clock.return_value = 195
                progress.finish({'status': 'budget_exhausted'})
        self.update.assert_called_once()
        self.assertEqual(self.update.call_args.kwargs['timeout'], 5)

    def test_progress_requests_are_clipped_and_skipped_after_deadline(self):
        with patch('review_progress.time.monotonic', return_value=100) as clock:
            with ReviewProgress('owner/repo', 1, {}, 'model', deadline=135) as progress:
                self.assertEqual(self.post.call_args.kwargs['timeout'], 5)
                clock.return_value = 103
                progress.phase('Only two seconds remain for progress')
                self.assertEqual(self.update.call_args.kwargs['timeout'], 2)
                self.update.reset_mock()
                clock.return_value = 136
                progress.finish({'status': 'budget_exhausted'})
                self.update.assert_not_called()

    def test_expired_loading_budget_does_not_create_a_comment(self):
        with patch('review_progress.time.monotonic', return_value=100):
            with ReviewProgress('owner/repo', 1, {}, 'model', deadline=125):
                pass
        self.post.assert_not_called()

    def test_publish_replaces_loading_and_finish_preserves_result(self):
        with self.progress() as progress:
            progress.publish("Testcase result")
            progress.finish({"status": "testcase_generated"})
        self.post.assert_called_once()
        self.update.assert_called_once()
        self.assertEqual(self.update.call_args.kwargs["json"]["body"], "Testcase result")
        self.delete.assert_not_called()

    def test_publish_only_recreates_a_confirmed_missing_comment(self):
        self.update.return_value.status_code = 404
        with self.progress() as progress:
            progress.publish("Testcase result")
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(self.post.call_args.kwargs["json"]["body"], "Testcase result")

    def test_ambiguous_publish_failure_does_not_create_another_comment(self):
        self.update.side_effect = requests.Timeout("Ambiguous PATCH")
        with self.progress() as progress:
            with self.assertRaises(requests.Timeout):
                progress.publish("Testcase result")
            self.assertTrue(progress.terminal_attempted)
            self.assertFalse(progress.finalized)
        self.post.assert_called_once()

    def test_two_testcase_jobs_publish_only_to_their_own_comment(self):
        self.post.return_value.json.side_effect = [{"id": 99}, {"id": 100}]
        with self.progress() as first, self.progress() as second:
            first.publish("First result")
            second.publish("Second result")
        self.assertEqual([call.args[0].rsplit("/", 1)[-1] for call in self.update.call_args_list], ["99", "100"])
        self.assertEqual(self.post.call_count, 2)
        self.delete.assert_not_called()

    def setUp(self):
        post = patch("review_progress.requests.post")
        update = patch("review_progress.requests.patch")
        delete = patch("review_progress.requests.delete")
        self.post = post.start()
        self.update = update.start()
        self.delete = delete.start()
        self.addCleanup(post.stop)
        self.addCleanup(update.stop)
        self.addCleanup(delete.stop)
        self.post.return_value.json.return_value = {"id": 99}
        self.delete.return_value.status_code = 204

    def progress(self):
        return ReviewProgress("owner/repo", 1, {}, "gemini-4-hydrogen", 456)

    def test_loading_image_avoids_github_muted_background(self):
        images = []

        class ImageParser(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if tag == "img":
                    images.append(dict(attrs))

        ImageParser().feed(self.progress()._body("Waiting", loading=True))
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]["src"], ANIMATION_URL)
        self.assertEqual(images[0]["width"], "192")
        self.assertNotIn("height", images[0])
        self.assertNotIn("style", images[0])

    def test_testcase_loading_and_terminal_states_use_testcase_label(self):
        progress = ReviewProgress("owner/repo", 1, {}, "model", 456, task="testcase")
        body = progress._body("Waiting", loading=True)
        self.assertIn("Yêu cầu testcase", body)
        self.assertIn("chờ kết quả testcase", body)
        self.assertNotIn("Yêu cầu review", body)
        self.assertNotIn("kết quả review", body)
        for status in ("skipped", "daily_quota_exhausted"):
            with self.subTest(status=status), progress:
                progress.finish({"status": status})
            self.assertNotIn("review", self.update.call_args.kwargs["json"]["body"])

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
        self.assertEqual(self.update.call_count, 2)
        for update in self.update.call_args_list:
            self.assertEqual(update.args[0], "https://api.github.com/repos/owner/repo/issues/comments/99")
        self.assertTrue(self.delete.call_args.args[0].endswith("/99"))

    def test_failure_removes_loading_and_preserves_exception(self):
        with self.assertRaises(RuntimeError):
            with self.progress():
                raise RuntimeError("private error")
        terminal = self.update.call_args.kwargs["json"]["body"]
        self.assertNotIn(ANIMATION_URL, terminal)
        self.assertNotIn("private error", terminal)
        self.assertIn("đã dừng", terminal)
        self.delete.assert_not_called()

    def test_every_terminal_status_removes_loading(self):
        for status in ["skipped", "unavailable", "daily_quota_exhausted", "budget_exhausted"]:
            with self.subTest(status=status), self.progress() as progress:
                progress.finish({"status": status})
            self.assertNotIn(ANIMATION_URL, self.update.call_args.kwargs["json"]["body"])
        self.delete.assert_not_called()

    def test_progress_api_failure_does_not_block_work(self):
        self.post.side_effect = requests.HTTPError("403")
        with self.progress() as progress:
            progress.phase("Still reviewing")
            progress.finish({"status": "reviewed"})
        self.update.assert_not_called()

    def test_patch_failure_does_not_fail_review(self):
        self.delete.side_effect = requests.HTTPError("403")
        self.update.side_effect = requests.HTTPError("503")
        with self.progress() as progress:
            progress.finish({"status": "reviewed"})

    def test_parallel_jobs_only_edit_their_own_comment(self):
        self.post.return_value.json.side_effect = [{"id": 99}, {"id": 100}]
        with self.progress() as first, self.progress() as second:
            second.finish({"status": "unavailable"})
            first.finish({"status": "reviewed"})
        self.assertTrue(self.update.call_args_list[0].args[0].endswith("/100"))
        self.assertTrue(self.delete.call_args.args[0].endswith("/99"))
        self.assertEqual(self.update.call_count, 1)

    def test_success_deletes_only_this_jobs_loading_and_status_ids(self):
        with self.progress() as progress:
            progress.track_status(101)
            progress.track_status(102)
            progress.track_status(101)
            progress.track_status(456)  # Original user request must never be deleted.
            progress.track_status(None)
            progress.track_status(True)
            progress.finish({"status": "reviewed"})
        self.assertEqual([item.args[0].rsplit("/", 1)[-1] for item in self.delete.call_args_list],
                         ["101", "102", "99"])
        self.update.assert_not_called()

    def test_failed_review_keeps_fallback_comments(self):
        with self.progress() as progress:
            progress.track_status(101)
            progress.finish({"status": "unavailable"})
        self.delete.assert_not_called()

    def test_cleanup_failure_keeps_success_and_removes_animation(self):
        self.delete.side_effect = requests.HTTPError("403")
        with self.progress() as progress:
            progress.finish({"status": "reviewed"})
        terminal = self.update.call_args.kwargs["json"]["body"]
        self.assertIn("Review hoàn tất", terminal)
        self.assertNotIn(ANIMATION_URL, terminal)

    def test_already_deleted_comment_is_treated_as_cleaned(self):
        self.delete.return_value.status_code = 404
        with self.progress() as progress:
            progress.finish({"status": "reviewed"})
        self.delete.return_value.raise_for_status.assert_not_called()
        self.update.assert_not_called()

    def test_original_request_id_cannot_be_used_as_loading_comment(self):
        self.post.return_value.json.return_value = {"id": 456}
        with self.progress() as progress:
            progress.finish({"status": "reviewed", "event": "REQUEST_CHANGES"})
        self.delete.assert_not_called()

    def test_cleanup_stops_when_its_time_budget_is_exhausted(self):
        with self.progress() as progress:
            progress.track_status(101)
            progress.track_status(102)
            with patch("review_progress.time.monotonic", side_effect=[0, 0, 13, 13]):
                progress.finish({"status": "reviewed"})
        self.delete.assert_called_once()
        self.assertTrue(self.delete.call_args.args[0].endswith("/101"))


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
