import json
import unittest
from unittest.mock import patch

import httpx
from google import genai
from google.genai import errors

import app
import review
import testcase


class GeminiRetryTests(unittest.TestCase):
    def run_with_statuses(self, statuses, daily_quota=False, deadline=None, schema=None, payload=None,
                          reject_additional_properties=False, timeout_ms=review.MODEL_TIMEOUT_MS,
                          response_text=None, finish_reason="STOP", no_candidates=False):
        calls = []
        self.calls = calls
        original_client = genai.Client

        def respond(request):
            calls.append(request)
            status = statuses[len(calls) - 1]
            wire_schema = json.loads(request.content)["generationConfig"]["responseSchema"]
            if reject_additional_properties and any(
                f'"{key}"' in json.dumps(wire_schema)
                for key in ("additionalProperties", "additional_properties")
            ):
                # Match the production API boundary, not just successful SDK serialization.
                return httpx.Response(400, json={"error": {
                    "code": 400, "status": "INVALID_ARGUMENT",
                    "message": "Invalid JSON payload received. Unknown name additional_properties",
                }})
            if isinstance(status, Exception):
                raise status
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
            result = json.dumps(payload if payload is not None else {"summary": "Reviewed", "comments": []})
            if response_text is not None:
                result = response_text
            if no_candidates:
                return httpx.Response(200, json={"candidates": []})
            return httpx.Response(200, json={"candidates": [{
                "content": {"role": "model", "parts": [{"text": result}]},
                "finishReason": finish_reason,
            }]})

        def make_client(**kwargs):
            options = kwargs["http_options"]
            self.timeout_ms = options.timeout
            # Keep the production retry policy, but avoid sleeping in tests.
            options.retry_options.initial_delay = 0
            options.retry_options.max_delay = 0
            options.retry_options.jitter = 0
            options.httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return original_client(**kwargs)

        with patch.object(review.genai, "Client", side_effect=make_client), patch.object(review.time, "sleep"):
            if schema is not None:
                result = review.call_gemini_json(
                    "test-key", "Test PR", testcase.SYSTEM_PROMPT, schema, deadline=deadline,
                    timeout_ms=timeout_ms,
                )
            else:
                result = review.call_gemini_review(
                    "test-key", "Test PR", "", "+ changed line", "gemini-4-hydrogen", deadline=deadline,
                )
        return result, len(calls)

    def test_testcase_timeout_is_independent_of_review_timeout(self):
        self.run_with_statuses([200], schema=testcase.TestcaseResult, payload={"tests": []}, timeout_ms=45_000)
        self.assertEqual(self.timeout_ms, 45_000)
        self.run_with_statuses([200])
        self.assertGreaterEqual(self.timeout_ms, 176_000)
        self.assertLessEqual(self.timeout_ms, 180_000)

    def test_review_sends_zero_temperature_and_boundary_checklist(self):
        self.run_with_statuses([200])
        wire = json.loads(self.calls[0].content)
        self.assertEqual(wire["generationConfig"]["temperature"], 0)
        instruction = wire["systemInstruction"]["parts"][0]["text"]
        self.assertIn("từng yêu cầu/tiêu chí nghiệm thu", instruction)
        self.assertIn("ngay dưới, bằng và ngay trên ngưỡng", instruction)
        self.assertIn("sau khi tìm thấy lỗi đầu tiên", instruction)
        self.assertIn("không ép đủ số lỗi", instruction)

    def test_testcase_keeps_existing_temperature(self):
        self.run_with_statuses(
            [200], schema=testcase.TestcaseResult, payload={"tests": [], "limitations": []},
        )
        wire = json.loads(self.calls[0].content)
        self.assertEqual(wire["generationConfig"]["temperature"], 0.2)

    def test_testcase_schema_survives_real_sdk_serialization(self):
        # Keep the actual SDK/schema conversion: mocking call_gemini_json hid the production failure.
        result, count = self.run_with_statuses(
            [200], schema=testcase.TestcaseResult, payload={"tests": [], "limitations": []},
        )
        self.assertIsInstance(result, testcase.TestcaseResult)
        self.assertEqual(count, 1)
        wire = json.loads(self.calls[0].content)
        line = wire["generationConfig"]["responseSchema"]["properties"]["tests"]["items"]["properties"]["line"]
        self.assertEqual(line["minimum"], 1)
        self.assertNotIn("exclusiveMinimum", line)

    def test_testcase_schema_is_accepted_by_the_api_contract(self):
        payload = {"tests": [{
            "path": "quiz.py", "line": 1, "explanation": "Division truncates fractions",
            "expected": "25.0", "contract_source": "pr_description",
            "contract_excerpt": "1 of 4 means 25 percent", "framework": "unittest",
            "test_path": "tests/test_gwen_percentage.py",
            "test_code": "import quiz\nimport unittest\nclass QuizTests(unittest.TestCase):\n"
                         "    def test_percentage(self):\n        self.assertEqual(quiz.percentage(1, 4), 25.0)\n",
            "assumptions": [],
        }], "limitations": []}
        result, count = self.run_with_statuses(
            [200], schema=testcase.TestcaseResult, payload=payload, reject_additional_properties=True,
        )
        self.assertEqual(count, 1)
        self.assertEqual(len(result.tests), 1)
        wire = json.loads(self.calls[0].content)["generationConfig"]["responseSchema"]
        self.assertNotIn('"additionalProperties"', json.dumps(wire))
        self.assertNotIn('"additional_properties"', json.dumps(wire))
        array = wire["properties"]["tests"]
        self.assertEqual(array.get("maxItems", array.get("max_items")), 3)
        self.assertIn("path", wire["properties"]["tests"]["items"]["required"])

    def test_api_schema_adapter_keeps_local_extra_field_validation(self):
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            self.run_with_statuses(
                [200], schema=testcase.TestcaseResult,
                payload={"tests": [], "limitations": [], "status": "passed"},
            )

    def test_transient_503_retries_and_recovers(self):
        result, count = self.run_with_statuses([503, 200])
        self.assertEqual(count, 2)
        self.assertEqual(result.summary, "Reviewed")

    def test_429_stops_without_retry(self):
        with self.assertRaises(review.ModelUnavailable) as caught:
            self.run_with_statuses([429])
        self.assertEqual(caught.exception.reason, "rate_limited")
        self.assertEqual(len(self.calls), 1)

    def test_persistent_503_stops_after_two_attempts(self):
        with self.assertRaises(review.ModelUnavailable) as caught:
            self.run_with_statuses([503, 503])
        self.assertEqual(caught.exception.reason, "overloaded")
        self.assertEqual(len(self.calls), 2)

    def test_daily_quota_429_is_classified_without_retry(self):
        with self.assertRaises(review.DailyQuotaExceeded):
            self.run_with_statuses([429], daily_quota=True)
        self.assertEqual(len(self.calls), 1)

    def test_network_read_timeout_is_classified_for_fallback(self):
        with self.assertRaises(review.ModelUnavailable) as caught:
            self.run_with_statuses([httpx.ReadTimeout("test"), httpx.ReadTimeout("test")])
        self.assertEqual(caught.exception.reason, "timeout")
        self.assertIsNone(caught.exception.http_status)
        self.assertEqual(len(self.calls), 1)

    def test_remaining_budget_reduces_model_timeout(self):
        with patch.object(review.time, "monotonic", return_value=100):
            self.run_with_statuses([200], deadline=106)
        self.assertEqual(self.timeout_ms, 3000)

    def test_503_retry_shares_original_model_deadline(self):
        with patch.object(review.time, "monotonic", return_value=100) as clock:
            def generate(*args, **kwargs):
                if clock.return_value == 100:
                    clock.return_value = 180
                    raise review.ModelUnavailable("model", "overloaded", 503)
                return review.ReviewResult(summary="OK")
            with patch.object(review, "call_gemini_json", side_effect=generate) as call, patch.object(
                review.time, "sleep",
            ) as sleep:
                review.call_gemini_review("key", "title", "", "+ line", deadline=350)
        self.assertEqual(call.call_count, 2)
        self.assertEqual([item.args[5] for item in call.call_args_list], [280, 280])
        self.assertTrue(all(item.kwargs['attempts'] == 1 for item in call.call_args_list))
        sleep.assert_called_once_with(2)

    def test_http_504_is_not_retried(self):
        with self.assertRaises(review.ModelUnavailable):
            self.run_with_statuses([504])
        self.assertEqual(len(self.calls), 1)

    def test_unterminated_review_json_is_classified_without_retry_or_content_leak(self):
        with self.assertRaises(review.ModelUnavailable) as caught:
            self.run_with_statuses([200], response_text='{"summary": "PRIVATE_SOURCE')
        self.assertEqual(caught.exception.reason, "invalid_response")
        self.assertNotIn("PRIVATE_SOURCE", str(caught.exception))
        self.assertEqual(len(self.calls), 1)

    def test_invalid_review_structure_is_classified(self):
        for payload in ({"summary": "Missing comments"}, {}, {"summary": "OK", "comments": "wrong"}, []):
            with self.subTest(payload=payload), self.assertRaises(review.ModelUnavailable) as caught:
                self.run_with_statuses([200], payload=payload)
            self.assertEqual(caught.exception.reason, "invalid_response")

    def test_incomplete_review_is_rejected_even_if_json_is_valid(self):
        for finish in ("MAX_TOKENS", "CONTINUATION", "SAFETY"):
            with self.subTest(finish=finish), self.assertRaises(review.ModelUnavailable) as caught:
                self.run_with_statuses([200], finish_reason=finish)
            self.assertEqual(caught.exception.reason, "incomplete_response")
            self.assertEqual(len(self.calls), 1)

    def test_empty_review_does_not_become_an_approval(self):
        for kwargs in ({"response_text": ""}, {"response_text": "   "}, {"no_candidates": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(review.ModelUnavailable) as caught:
                self.run_with_statuses([200], **kwargs)
            self.assertEqual(caught.exception.reason, "incomplete_response")

    def test_insufficient_budget_does_not_call_model(self):
        with patch.object(review.time, "monotonic", return_value=100), patch.object(review.genai, "Client") as client:
            with self.assertRaises(review.ModelUnavailable) as caught:
                review.call_gemini_review("key", "title", "", "+ line", deadline=104)
        self.assertEqual(caught.exception.reason, 'timeout')
        client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
