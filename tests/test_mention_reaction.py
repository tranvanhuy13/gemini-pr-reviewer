import os
import unittest
from unittest.mock import patch

import requests
from fastapi.testclient import TestClient

import app as entrypoint
import test_vercel_app


class MentionReactionTests(unittest.TestCase):
    post_event = test_vercel_app.VercelAppTests.post_event
    review_payload = test_vercel_app.VercelAppTests.review_payload

    def setUp(self):
        env = patch.dict(os.environ, {
            "GITHUB_WEBHOOK_SECRET": "test-secret", "GEMINI_API_KEY": "test-key",
            "UPSTASH_REDIS_REST_URL": "", "UPSTASH_REDIS_REST_TOKEN": "",
        })
        env.start()
        self.addCleanup(env.stop)
        self.client = TestClient(entrypoint.app)

    def test_accepted_mentions_react_once_before_the_requested_job(self):
        job = entrypoint.github_app
        for command, mode in (("@gw rv", "review"), ("@gwen review", "review"),
                              ("@GW TC", "testcase"), ("@gwen test", "testcase"),
                              ("@gw", "help"), ("@gwen typo", "help")):
            with self.subTest(command=command):
                events = []

                def react(*args, **kwargs):
                    events.append("eyes")
                    self.assertTrue(args[0].endswith("/issues/comments/456/reactions"))
                    self.assertEqual(kwargs["json"], {"content": "eyes"})
                    self.assertEqual(kwargs["headers"]["Authorization"], "Bearer token")
                    self.assertEqual(kwargs["timeout"], 5)
                    response = requests.Response()
                    response.status_code = 201
                    return response

                with patch.object(job, "_get_installation_token", return_value="token") as token, patch.object(
                    job.requests, "post", side_effect=react,
                ) as post, patch.object(job, "run_pr_review", side_effect=lambda **kw: events.append("review")), patch.object(
                    job, "run_pr_testcase", side_effect=lambda *a: events.append("testcase"),
                ), patch.object(job, "post_status_comment", side_effect=lambda *a, **kw: events.append("help")):
                    response = self.post_event("issue_comment", self.review_payload(command))
                self.assertEqual(response.status_code, 202)
                self.assertEqual(events, ["eyes", mode])
                token.assert_called_once_with(123)
                post.assert_called_once()

    def test_reaction_errors_do_not_stop_review_testcase_or_help(self):
        job = entrypoint.github_app
        for error in (requests.Timeout("timeout"), requests.HTTPError("403 forbidden")):
            for command in ("@gw rv", "@gw tc", "@gw typo"):
                with self.subTest(error=type(error).__name__, command=command), patch.object(
                    job, "_get_installation_token", return_value="token",
                ), patch.object(job.requests, "post", side_effect=error) as post, patch.object(
                    job, "run_pr_review", return_value={"status": "reviewed"},
                ) as review, patch.object(job, "run_pr_testcase") as testcase, patch.object(
                    job, "post_status_comment",
                ) as help_reply:
                    response = self.post_event("issue_comment", self.review_payload(command))
                    self.assertEqual(response.status_code, 202)
                    self.assertEqual(review.call_count + testcase.call_count + help_reply.call_count, 1)
                    post.assert_called_once()

    def test_ignored_comments_never_react_or_request_credentials(self):
        job = entrypoint.github_app
        for override in ({"sender": {"login": "other", "type": "User"}},
                         {"sender": {"login": "gwen[bot]", "type": "Bot"}},
                         {"action": "edited"}, {"issue": {"number": 1}},
                         {"comment": {"id": 456, "body": "@gwen-review rv"}},
                         {"comment": {"id": 456, "body": "regular comment"}}):
            with self.subTest(override=override), patch.object(job, "_get_installation_token") as token, patch.object(
                job.requests, "post",
            ) as post:
                response = self.post_event("issue_comment", {**self.review_payload("@gw rv"), **override})
                self.assertEqual(response.json()["status"], "ignored")
                token.assert_not_called()
                post.assert_not_called()

    def test_existing_reaction_is_success_and_missing_comment_id_is_skipped(self):
        job = entrypoint.github_app
        response = requests.Response()
        response.status_code = 200
        with patch.object(job.requests, "post", return_value=response) as post, patch.object(job.logger, "warning") as warn:
            job._react_to_mention("owner/repo", 456, "token")
            for comment_id in (None, 0, -1, True, "456"):
                job._react_to_mention("owner/repo", comment_id, "token")
            post.assert_called_once()
            warn.assert_not_called()
