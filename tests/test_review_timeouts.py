import os
import unittest
from unittest.mock import patch

import httpx

import app  # noqa: F401 - initializes the shared script import path
import review
import test_model_fallback


class ReviewTimeoutTests(unittest.TestCase):
    def test_attempt_reserves_fallback_setup_and_publication(self):
        with patch.object(review.time, 'monotonic', return_value=100):
            self.assertEqual(review.review_attempt_deadline(370, reserve_fallback=True), 205)
            self.assertEqual(review.review_attempt_deadline(370), 340)
            self.assertEqual(review.review_attempt_deadline(1360, reserve_fallback=True), 700)

    def test_minimum_budget_boundaries(self):
        with patch.object(review.time, 'monotonic', return_value=100):
            # 15 seconds for each attempt, 30 for switching, 30 for publication.
            self.assertEqual(review.review_attempt_deadline(190, reserve_fallback=True), 115)
            # With less time, use a single attempt instead of two unusable slots.
            self.assertEqual(review.review_attempt_deadline(189, reserve_fallback=True), 159)
            self.assertEqual(review.review_attempt_deadline(145), 115)
            with self.assertRaises(review.ReviewBudgetExceeded):
                review.review_attempt_deadline(144.9)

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


class ReviewFallbackBudgetTests(unittest.TestCase):
    run_review = test_model_fallback.ModelFallbackTests.run_review

    def setUp(self):
        env = patch.dict(os.environ, {'VERCEL': '1'}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        test_model_fallback.ModelFallbackTests.setUp(self)
        clock = patch.object(review.time, 'monotonic', return_value=100)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def test_local_deadline_exhaustion_falls_back_and_keeps_publication_time(self):
        allocations = []

        def generate(*args, **kwargs):
            allocations.append((args[4], self.clock.return_value, args[5]))
            if len(allocations) == 1:
                self.clock.return_value = args[5]
                raise review.ReviewBudgetExceeded()
            self.clock.return_value += 80
            return review.ReviewResult(summary='Complete fallback')

        with patch.object(review, 'build_review_prompt', return_value='x' * 100000), patch.object(
            review, 'call_gemini_json', side_effect=generate,
        ):
            result = self.run_review()
        self.assertEqual(result['status'], 'reviewed')
        self.assertEqual(result['model'], review.MODEL_PRIORITY[1])
        self.assertEqual(allocations[0][2], 205)
        self.assertEqual(allocations[1][2], 340)
        self.assertGreaterEqual(allocations[1][2] - allocations[1][1], 100)
        self.assertGreaterEqual(370 - self.clock.return_value, 30)
        self.mocks['post_review'].assert_called_once()
        self.assertEqual(self.mocks['post_review'].call_args.kwargs['deadline'], 370)

    def test_503_at_attempt_deadline_switches_without_retrying_or_stopping_job(self):
        models = []

        def generate(*args, **kwargs):
            models.append(args[4])
            if len(models) == 1:
                self.clock.return_value = args[5]
                raise review.ModelUnavailable(args[4], 'overloaded', 503)
            return review.ReviewResult(summary='Fallback')

        with patch.object(review, 'call_gemini_json', side_effect=generate), patch.object(
            review.time, 'sleep',
        ) as sleep:
            result = self.run_review()
        self.assertEqual(result['status'], 'reviewed')
        self.assertEqual(models, list(review.MODEL_PRIORITY[:2]))
        sleep.assert_not_called()

    def test_sdk_transport_timeout_still_allows_a_complete_fallback_review(self):
        original_client = review.genai.Client
        requests_sent = []

        def respond(request):
            requests_sent.append(request)
            if len(requests_sent) == 1:
                self.clock.return_value += request.extensions['timeout']['read']
                raise httpx.ReadTimeout('Simulated slow provider', request=request)
            return httpx.Response(200, json={'candidates': [{
                'content': {'role': 'model', 'parts': [{'text': '{"summary":"Complete","comments":[]}'}]},
                'finishReason': 'STOP',
            }]})

        def client(**kwargs):
            kwargs['http_options'].httpx_client = httpx.Client(transport=httpx.MockTransport(respond))
            return original_client(**kwargs)

        with patch.object(review.genai, 'Client', side_effect=client):
            result = self.run_review()
        self.assertEqual(result['status'], 'reviewed')
        self.assertEqual(result['model'], review.MODEL_PRIORITY[1])
        self.assertEqual(len(requests_sent), 2)
        self.assertLessEqual(requests_sent[0].extensions['timeout']['read'], 105)
        self.assertGreaterEqual(requests_sent[1].extensions['timeout']['read'], 100)
        self.mocks['post_review'].assert_called_once()

    def test_cooling_models_do_not_consume_the_primary_allocation(self):
        with patch.object(review, 'ModelState') as state, patch.object(
            review, 'call_gemini_review', side_effect=[
                review.ModelUnavailable(review.MODEL_PRIORITY[1], 'timeout'),
                review.ReviewResult(summary='Fallback'),
            ],
        ) as call:
            state.return_value.acquire.side_effect = [False, True, True]
            result = self.run_review()
        self.assertEqual(result['model'], review.MODEL_PRIORITY[2])
        self.assertEqual(call.call_args_list[0].kwargs['deadline'], 205)
        self.assertEqual(call.call_args_list[1].kwargs['deadline'], 340)

    def test_last_candidate_keeps_all_available_model_time(self):
        with patch.object(review, 'call_gemini_review', return_value=review.ReviewResult()) as call:
            self.run_review(review.MODEL_PRIORITY[-1])
        self.assertEqual(call.call_args.kwargs['deadline'], 340)

    def test_context_and_model_selection_do_not_spend_publication_reserve(self):
        def context(*args, **kwargs):
            self.assertEqual(kwargs['deadline'], 325)
            self.clock.return_value = 326
            return {'reports': [], 'notes': []}

        self.mocks['get_artifact_context'].side_effect = context
        with patch.object(review, 'call_gemini_review') as call:
            result = self.run_review()
        self.assertEqual(result['status'], 'budget_exhausted')
        call.assert_not_called()
        self.mocks['post_review'].assert_not_called()
        self.assertEqual(self.mocks['get_pr_info'].call_args.kwargs['deadline'], 325)
        self.assertEqual(self.mocks['get_pr_files'].call_args.kwargs['deadline'], 325)

    def test_no_fallback_call_when_delayed_primary_leaves_less_than_minimum(self):
        def generate(*args, **kwargs):
            self.clock.return_value = 326
            raise review.ModelUnavailable(args[4], 'timeout')

        with patch.object(review, 'call_gemini_json', side_effect=generate) as call:
            result = self.run_review()
        self.assertEqual(result['status'], 'budget_exhausted')
        call.assert_called_once()
        self.mocks['post_review'].assert_not_called()

    def test_progress_delay_reduces_budget_before_model_starts(self):
        def progress(message):
            self.clock.return_value += 10

        self.progress.phase.side_effect = progress
        with patch.object(review, 'call_gemini_review', return_value=review.ReviewResult()) as call:
            self.run_review()
        # Two progress requests took 20s; the primary gets (220 - 30) / 2.
        self.assertEqual(call.call_args.kwargs['deadline'], 215)

    def test_external_deadline_is_never_reset_or_extended(self):
        with patch.object(review, 'call_gemini_review', return_value=review.ReviewResult()) as call:
            review.run_pr_review('owner/repo', 1, 'token', 'key', deadline=345)
        self.assertEqual(call.call_args.kwargs['deadline'], 192.5)
        self.assertEqual(self.mocks['post_review'].call_args.kwargs['deadline'], 345)

    def test_handler_includes_token_acquisition_in_original_deadline(self):
        job = app.github_app

        def token(installation_id):
            self.clock.return_value = 125
            return 'test-token'

        with patch.dict(os.environ, {'GEMINI_API_KEY': 'test-key'}), patch.object(
            job, '_get_installation_token', side_effect=token,
        ), patch.object(job, '_react_to_mention'), patch.object(job, 'run_pr_review') as run:
            job._handle_review_job('owner/repo', 1, 123, 456)
        self.assertEqual(run.call_args.kwargs['deadline'], 370)
