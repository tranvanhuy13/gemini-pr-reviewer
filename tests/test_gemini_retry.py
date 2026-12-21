import json
import unittest
from unittest.mock import patch

import httpx
from google import genai
from google.genai import errors

import app
import review


class GeminiRetryTests(unittest.TestCase):
    def run_with_statuses(self, statuses, daily_quota=False):
        calls = []
        self.calls = calls
        original_client = genai.Client

        def respond(request):
            calls.append(request)
            status = statuses[len(calls) - 1]
            if status != 200:
                error = {
                    "code": status, "message": "Temporary test error",
                    "status": "UNAVAILABLE" if status == 503 else "RESOURCE_EXHAUSTED",
                }
                if daily_quota:
                    error["details"] = [{
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}],
                    }]
                return httpx.Response(status, json={"error": error})
            result = json.dumps({"summary": "Reviewed", "comments": []})
            return httpx.Response(200, json={"candidates": [{
                "content": {"role": "model", "parts": [{"text": result}]},
                "finishReason": "STOP",
            }]})

        def make_client(**kwargs):
            options = kwargs["http_options"]
            # Keep the production retry policy, but avoid sleeping in tests.
            options.retry_options.initial_delay = 0
            options.retry_options.max_delay = 0
            options.retry_options.jitter = 0
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return original_client(**kwargs)

        with patch.object(review.genai, "Client", side_effect=make_client):
            result = review.call_gemini_review(
                "test-key", "Test PR", "", "+ changed line", "gemini-4-hydrogen"
            )
        return result, len(calls)

    def test_transient_503_retries_and_recovers(self):
        result, count = self.run_with_statuses([503, 503, 200])
        self.assertEqual(count, 3)
        self.assertEqual(result.summary, "Reviewed")

    def test_429_stops_without_retry(self):
        with self.assertRaises(review.ModelUnavailable) as caught:
            self.run_with_statuses([429])
        self.assertEqual(caught.exception.reason, "rate_limited")
        self.assertEqual(len(self.calls), 1)

    def test_persistent_503_stops_after_three_attempts(self):
        with self.assertRaises(review.ModelUnavailable) as caught:
            self.run_with_statuses([503, 503, 503])
        self.assertEqual(caught.exception.reason, "overloaded")
        self.assertEqual(len(self.calls), 3)

    def test_daily_quota_429_is_classified_without_retry(self):
        with self.assertRaises(review.DailyQuotaExceeded):
            self.run_with_statuses([429], daily_quota=True)
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
