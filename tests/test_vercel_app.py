import hashlib
import hmac
import json
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as entrypoint


class VercelAppTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"GITHUB_WEBHOOK_SECRET": "test-secret"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = TestClient(entrypoint.app)

    def post_event(self, event, payload):
        body = json.dumps(payload).encode()
        signature = hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()
        return self.client.post(
            "/webhook", content=body,
            headers={"X-GitHub-Event": event,
                     "X-Hub-Signature-256": "sha256=" + signature},
        )

    def test_health(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")

    def test_unsigned_webhook_rejected(self):
        self.assertEqual(self.client.post("/webhook", json={}).status_code, 401)

    def test_signed_ping(self):
        response = self.post_event("ping", {})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["status"], "pong")

    def review_payload(self, command):
        return {
            "action": "created",
            "issue": {"number": 1, "pull_request": {}},
            "sender": {"login": "tranvanhuy13", "type": "User"},
            "comment": {"id": 456, "body": command},
            "repository": {"full_name": "tranvanhuy13/gemini-pr-reviewer"},
            "installation": {"id": 123},
        }

    def test_review_background_job_runs(self):
        for command in (
            "@gwen rv", "@gwen review", "@gw rv", "@gw review",
            "@GW REVIEW", "Please @gwen review this PR.", "@gw\trv",
            "@gwen   review", "@gw review!",
        ):
            with self.subTest(command=command):
                with patch.object(entrypoint.github_app, "_handle_review_job") as job:
                    response = self.post_event("issue_comment", self.review_payload(command))
                self.assertEqual(response.status_code, 202)
                self.assertEqual(response.json()["status"], "queued")
                job.assert_called_once_with("tranvanhuy13/gemini-pr-reviewer", 1, 123, 456)

    def test_old_and_partial_commands_are_ignored(self):
        for command in (
            "@huy-reviewer review", "@gemini-bot review", "@gwen", "@gw",
            "@gwen reviews", "@gw reviewer", "@gwen rv123", "@gw review-more",
            "someone@gwen review", "@@gw review", "@gwen-review rv",
            "@gwenreview", "@gw\nreview", "review", "",
            "@gw tcs", "@gwen testcase-more", "@gw tc123", "@gwen\ntc", "@@gw tc",
            "@gwen tests", "@gw testing", "@gw test-more", "@gw test123", "someone@gwen test",
        ):
            with self.subTest(command=command):
                with patch.object(entrypoint.github_app, "_handle_review_job") as job:
                    response = self.post_event("issue_comment", self.review_payload(command))
                self.assertEqual(response.json()["reason"], "no_trigger")
                job.assert_not_called()

    def test_testcase_aliases_dispatch_separately(self):
        for command in ("@gw tc", "@gw testcase", "@gwen tc", "@gwen testcase",
                        "@gw test", "@gwen test", "@GW TEST", "@GW TC", "Nhờ @gwen\ttestcase nhé."):
            with self.subTest(command=command), patch.object(
                entrypoint.github_app, "_handle_testcase_job"
            ) as testcase_job, patch.object(entrypoint.github_app, "_handle_review_job") as review_job:
                response = self.post_event("issue_comment", self.review_payload(command))
                self.assertEqual(response.json()["status"], "queued")
                testcase_job.assert_called_once_with("tranvanhuy13/gemini-pr-reviewer", 1, 123, 456)
                review_job.assert_not_called()

    def test_first_command_selects_only_one_mode(self):
        for command, expected in (("@gw tc then @gw review", "tc"),
                                  ("@gw review then @gw tc", "review")):
            with self.subTest(command=command), patch.object(
                entrypoint.github_app, "_handle_testcase_job"
            ) as tc, patch.object(entrypoint.github_app, "_handle_review_job") as review_job:
                self.post_event("issue_comment", self.review_payload(command))
                self.assertEqual(tc.call_count, int(expected == "tc"))
                self.assertEqual(review_job.call_count, int(expected == "review"))

    def test_testcase_permissions_and_event_checks(self):
        for override in ({"sender": {"login": "other", "type": "User"}},
                         {"sender": {"login": "tranvanhuy13", "type": "Bot"}},
                         {"action": "edited"}, {"issue": {"number": 1}}):
            payload = {**self.review_payload("@gw tc"), **override}
            with patch.object(entrypoint.github_app, "_handle_testcase_job") as job:
                response = self.post_event("issue_comment", payload)
                self.assertEqual(response.json()["status"], "ignored")
                job.assert_not_called()

    def test_unauthorized_user_cannot_trigger_review(self):
        payload = self.review_payload("@gwen review")
        payload["sender"]["login"] = "someone-else"
        with patch.object(entrypoint.github_app, "_handle_review_job") as job:
            response = self.post_event("issue_comment", payload)
        self.assertEqual(response.json()["status"], "ignored")
        job.assert_not_called()

    def test_bot_status_comment_does_not_trigger_itself(self):
        payload = {
            "action": "created", "issue": {"number": 1, "pull_request": {}},
            "sender": {"login": "gwen[bot]", "type": "Bot"},
            "comment": {"body": "Try @gwen review"},
        }
        with patch.object(entrypoint.github_app, "_handle_review_job") as job:
            response = self.post_event("issue_comment", payload)
        self.assertEqual(response.json()["status"], "ignored")
        job.assert_not_called()


if __name__ == "__main__":
    unittest.main()
