import os
import unittest
from unittest.mock import patch

import app  # noqa: F401 - initializes the shared script import path
import review


class ReviewTimeoutTests(unittest.TestCase):
    def test_input_size_scales_budget_and_caps_it(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(review.review_model_seconds("model", ""), 180)
            self.assertGreater(review.review_model_seconds("model", "x" * 30000), 180)
            self.assertEqual(review.review_model_seconds("model", "x" * 150000), 600)
            self.assertGreaterEqual(review.review_total_seconds(), 2 * 600 + 60)

    def test_per_model_override_and_global_base(self):
        with patch.dict(os.environ, {
            "REVIEW_MODEL_SECONDS": "240",
            "REVIEW_MODEL_TIMEOUTS": '{"slow": 360}',
        }, clear=True):
            self.assertEqual(review.review_model_seconds("slow", ""), 360)
            self.assertEqual(review.review_model_seconds("other", ""), 240)

    def test_invalid_settings_keep_finite_defaults(self):
        for value in ("0", "-1", "inf", "bad"):
            with self.subTest(value=value), patch.dict(os.environ, {
                "REVIEW_MODEL_SECONDS": value, "REVIEW_TOTAL_SECONDS": value,
                "REVIEW_MODEL_TIMEOUTS": value,
            }, clear=True):
                self.assertEqual(review.review_model_seconds("model", ""), 180)
                self.assertEqual(review.review_total_seconds(), 1260)

    def test_scaling_boundaries_include_system_prompt(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(review, "SYSTEM_PROMPT", ""):
            self.assertEqual(review.review_model_seconds("model", "x" * 15000), 180)
            self.assertEqual(review.review_model_seconds("model", "x" * 15001), 240)
            self.assertEqual(review.review_model_seconds("model", "x" * 30000), 240)
            self.assertEqual(review.review_model_seconds("model", "x" * 30001), 300)

    def test_platform_and_absolute_limits(self):
        with patch.dict(os.environ, {"REVIEW_TOTAL_SECONDS": "99999"}, clear=True):
            self.assertEqual(review.review_total_seconds(), 3600)
            with patch.dict(os.environ, {"VERCEL": "1"}):
                self.assertEqual(review.review_total_seconds(), 270)

    def test_model_deadline_clips_large_request_and_retry(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(
            review.time, "monotonic", return_value=100,
        ), patch.object(review, "call_gemini_json", return_value=review.ReviewResult()) as call:
            review.call_gemini_review("key", "title", "", "+ line", deadline=150)
        self.assertEqual(call.call_args.args[5], 150)

    def test_sdk_timeout_can_exceed_old_shared_budget(self):
        with patch.object(review.time, "monotonic", return_value=100), patch.object(
            review.genai, "Client", side_effect=RuntimeError("captured"),
        ) as client:
            with self.assertRaisesRegex(RuntimeError, "captured"):
                review.call_gemini_json("key", "small", "", review.ReviewResult,
                                        deadline=700, timeout_ms=600000, attempts=1)
        self.assertEqual(client.call_args.kwargs["http_options"].timeout, 597000)
