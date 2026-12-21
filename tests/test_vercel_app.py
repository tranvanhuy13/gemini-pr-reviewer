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

    def test_review_background_job_runs(self):
        payload = {
            "action": "created",
            "issue": {"number": 1, "pull_request": {}},
            "sender": {"login": "tranvanhuy13", "type": "User"},
            "comment": {"id": 456, "body": "@huy-reviewer review"},
            "repository": {"full_name": "tranvanhuy13/gemini-pr-reviewer"},
            "installation": {"id": 123},
        }
        with patch.object(entrypoint.github_app, "_handle_review_job") as job:
            response = self.post_event("issue_comment", payload)
        self.assertEqual(response.status_code, 202)
        job.assert_called_once_with("tranvanhuy13/gemini-pr-reviewer", 1, 123, 456)

        payload["comment"]["body"] = "@gemini-bot review"
        with patch.object(entrypoint.github_app, "_handle_review_job") as job:
            self.assertEqual(self.post_event("issue_comment", payload).status_code, 202)
        job.assert_called_once_with("tranvanhuy13/gemini-pr-reviewer", 1, 123, 456)

    def test_bot_status_comment_does_not_trigger_itself(self):
        payload = {
            "action": "created", "issue": {"number": 1, "pull_request": {}},
            "sender": {"login": "huy-reviewer[bot]", "type": "Bot"},
            "comment": {"body": "Try @huy-reviewer review"},
        }
        with patch.object(entrypoint.github_app, "_handle_review_job") as job:
            response = self.post_event("issue_comment", payload)
        self.assertEqual(response.json()["status"], "ignored")
        job.assert_not_called()


if __name__ == "__main__":
    unittest.main()
