import hashlib
import hmac
import fnmatch
import json
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as entrypoint


class VercelPackagingTests(unittest.TestCase):
    def test_include_files_fits_schema_and_covers_runtime_modules(self):
        config = json.loads((entrypoint.ROOT / 'vercel.json').read_text(encoding='utf-8'))
        pattern = config['functions']['app.py']['includeFiles']
        # Vercel's schema rejects longer strings before any build starts.
        self.assertLessEqual(len(pattern), 256)
        alternatives = pattern[1:-1].split(',') if pattern.startswith('{') and pattern.endswith('}') else [pattern]
        required = [entrypoint.ROOT / 'github-app' / 'app.py',
                    *(entrypoint.ROOT / '.github' / 'scripts').glob('*.py')]
        for path in required:
            relative = path.relative_to(entrypoint.ROOT).as_posix()
            with self.subTest(module=relative):
                self.assertTrue(any(fnmatch.fnmatchcase(relative, item) for item in alternatives),
                                f'Runtime module missing from includeFiles: {relative}')


class VercelAppTests(unittest.TestCase):
    def setUp(self):
        reaction = patch.object(entrypoint.github_app, "_react_to_mention")
        reaction.start()
        self.addCleanup(reaction.stop)
        self.env = patch.dict(os.environ, {
            "GITHUB_WEBHOOK_SECRET": "test-secret",
            "UPSTASH_REDIS_REST_URL": "", "UPSTASH_REDIS_REST_TOKEN": "",
        })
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

    def test_json_error_is_not_logged_as_cost_guard(self):
        job = entrypoint.github_app
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            job, "_get_installation_token", return_value="test-token",
        ), patch.object(job, "run_pr_review", side_effect=json.JSONDecodeError(
            "Unterminated string", '{"summary": "unfinished', 12,
        )), patch.object(job, "post_status_comment"), patch.object(job, "logger") as logger:
            job._handle_review_job("owner/repo", 35, 123, 456)
        logger.exception.assert_called_once()
        logger.warning.assert_not_called()

    def test_actual_cost_guard_has_separate_log_classification(self):
        job = entrypoint.github_app
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch.object(
            job, "_get_installation_token", return_value="test-token",
        ), patch.object(job, "run_pr_review", side_effect=job.CostGuardError("blocked")), patch.object(
            job, "logger",
        ) as logger:
            job._handle_review_job("owner/repo", 35, 123, 456)
        logger.warning.assert_called_once()
        logger.exception.assert_not_called()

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
            "@huy-reviewer review", "@gemini-bot review",
            "someone@gwen review", "@@gw review", "@gwen-review rv",
            "@gwenreview", "review", "", "@@gw tc", "someone@gwen test",
        ):
            with self.subTest(command=command):
                with patch.object(entrypoint.github_app, "_handle_review_job") as job:
                    response = self.post_event("issue_comment", self.review_payload(command))
                self.assertEqual(response.json()["reason"], "no_trigger")
                job.assert_not_called()

    def test_invalid_bot_commands_queue_help_instead_of_model_jobs(self):
        for command in ("@gw", "@gwen", "@gw typo", "@gwen reviews", "@gw reviewer",
                        "@gwen rv123", "@gw review-more", "@gw\nreview", "@gw tcs",
                        "@gwen testcase-more", "@gw tc123", "@gwen\ntc", "@gwen tests",
                        "@gw testing", "@gw test-more", "@gw test123", "Nhờ @GW help"):
            with self.subTest(command=command), patch.object(
                entrypoint.github_app, "_handle_invalid_command_job"
            ) as help_job, patch.object(entrypoint.github_app, "_handle_review_job") as review_job, patch.object(
                entrypoint.github_app, "_handle_testcase_job"
            ) as testcase_job:
                response = self.post_event("issue_comment", self.review_payload(command))
                self.assertEqual(response.json()["reason"], "invalid_command")
                help_job.assert_called_once_with("tranvanhuy13/gemini-pr-reviewer", 1, 123, 456)
                review_job.assert_not_called()
                testcase_job.assert_not_called()

    def test_invalid_command_posts_help_without_gemini(self):
        with patch.object(entrypoint.github_app, "_get_installation_token", return_value="token"), patch(
            "review.requests.post"
        ) as post, patch.object(entrypoint.github_app, "run_pr_review") as review_job, patch.object(
            entrypoint.github_app, "run_pr_testcase"
        ) as testcase_job:
            response = self.post_event("issue_comment", self.review_payload("@gw invalid"))
        self.assertEqual(response.json()["reason"], "invalid_command")
        post.assert_called_once()
        body = post.call_args.kwargs["json"]["body"]
        self.assertIn("Không tìm thấy lệnh hợp lệ", body)
        self.assertIn("#issuecomment-456", body)
        self.assertIn("`@gw rv`", body)
        self.assertIn("`@gw tc`", body)
        self.assertIn("`@gwen`", body)
        self.assertNotIn("yêu cầu review", body)
        review_job.assert_not_called()
        testcase_job.assert_not_called()

    def test_invalid_command_keeps_sender_and_event_guards(self):
        for override in ({"sender": {"login": "other", "type": "User"}},
                         {"sender": {"login": "tranvanhuy13", "type": "Bot"}},
                         {"action": "edited"}, {"issue": {"number": 1}}):
            with self.subTest(override=override), patch.object(
                entrypoint.github_app, "_handle_invalid_command_job"
            ) as job:
                response = self.post_event("issue_comment", {**self.review_payload("@gw bad"), **override})
                self.assertEqual(response.json()["status"], "ignored")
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
