import os
import time
import unittest
from unittest.mock import Mock, patch

import fakeredis
import requests

import app
import review
from review_model_state import ModelState
import test_model_fallback


class SharedModelStateTests(unittest.TestCase):
    def setUp(self):
        self.redis = fakeredis.FakeRedis(decode_responses=True)
        env = patch.dict(os.environ, {
            'UPSTASH_REDIS_REST_URL': 'https://redis.example',
            'UPSTASH_REDIS_REST_TOKEN': 'secret',
        })
        env.start()
        self.addCleanup(env.stop)

        def post(url, **kwargs):
            self.assertEqual(url, 'https://redis.example')
            self.assertEqual(kwargs['timeout'], (1, 1))
            self.assertFalse(kwargs['allow_redirects'])
            result = self.redis.execute_command(*kwargs['json'])
            return Mock(json=Mock(return_value={'result': result}))

        transport = patch('review_model_state.requests.post', side_effect=post)
        self.transport = transport.start()
        self.addCleanup(transport.stop)
        self.first = self.new_state()
        self.second = self.new_state()
        self.model = review.MODEL_PRIORITY[0]

    def new_state(self, key='test-key'):
        return ModelState(key, time.monotonic() + 270)

    def expire_cooldown(self, state=None):
        self.redis.hset((state or self.first).prefix + self.model, 'until', 0)

    def test_cooldown_shared_between_instances_and_recovery_is_exclusive(self):
        self.assertTrue(self.first.acquire(self.model))
        self.first.failure(self.model, 'overloaded')
        self.assertFalse(self.second.acquire(self.model))
        self.expire_cooldown()
        self.assertTrue(self.first.acquire(self.model))
        self.assertFalse(self.second.acquire(self.model))
        self.first.success(self.model)
        self.assertTrue(self.second.acquire(self.model))

    def test_recovery_lease_covers_long_review_deadline(self):
        self.first.deadline = time.monotonic() + 1260
        self.first.failure(self.model, 'timeout')
        self.expire_cooldown()
        self.assertTrue(self.first.acquire(self.model))
        now = int(self.redis.time()[0])
        lease = int(self.redis.hget(self.first.prefix + self.model, 'lease'))
        self.assertGreaterEqual(lease - now, 1274)
        self.assertFalse(self.second.acquire(self.model))

    def test_cooldown_lengths(self):
        for reason, seconds in [('timeout', 120), ('overloaded', 300), ('daily_quota', 3600)]:
            with self.subTest(reason=reason):
                self.redis.flushall()
                self.first.failure(self.model, reason)
                now = int(self.redis.time()[0])
                until = int(self.redis.hget(self.first.prefix + self.model, 'until'))
                self.assertAlmostEqual(until - now, seconds, delta=1)

    def test_expired_lease_cannot_clear_newer_failure(self):
        self.first.failure(self.model, 'timeout')
        self.expire_cooldown()
        self.assertTrue(self.first.acquire(self.model))
        self.redis.hset(self.first.prefix + self.model, 'lease', 0)
        self.assertTrue(self.second.acquire(self.model))
        self.second.failure(self.model, 'overloaded')
        self.first.success(self.model)
        self.assertFalse(self.new_state().acquire(self.model))

    def test_inflight_healthy_success_does_not_erase_concurrent_failure(self):
        self.assertTrue(self.first.acquire(self.model))
        self.assertTrue(self.second.acquire(self.model))
        self.first.failure(self.model, 'timeout')
        self.second.success(self.model)
        self.assertFalse(self.new_state().acquire(self.model))

    def test_release_allows_recovery_after_unexpected_error(self):
        self.first.failure(self.model, 'timeout')
        self.expire_cooldown()
        self.first.acquire(self.model)
        self.first.release(self.model)
        self.assertTrue(self.second.acquire(self.model))

    def test_api_keys_and_environments_are_isolated(self):
        self.first.failure(self.model, 'daily_quota')
        self.assertTrue(self.new_state('different-key').acquire(self.model))
        with patch.dict(os.environ, {'VERCEL_ENV': 'preview'}):
            self.assertTrue(self.new_state().acquire(self.model))
        self.assertNotIn('test-key', self.first.prefix)

    def test_missing_config_and_storage_outage_fail_open(self):
        with patch.dict(os.environ, {'UPSTASH_REDIS_REST_TOKEN': ''}):
            self.assertTrue(self.new_state().acquire(self.model))
        self.transport.assert_not_called()
        self.transport.side_effect = requests.Timeout('unavailable')
        self.assertTrue(self.first.acquire(self.model))
        self.assertTrue(self.first.acquire(self.model))
        self.assertEqual(self.transport.call_count, 1)


class ReviewStateIntegrationTests(unittest.TestCase):
    setUp = test_model_fallback.ModelFallbackTests.setUp
    run_review = test_model_fallback.ModelFallbackTests.run_review

    def test_review_skips_cooling_models_and_does_not_probe(self):
        with patch.object(review, 'ModelState') as state, patch.object(
            review, 'call_gemini_review', return_value=review.ReviewResult(summary='OK'),
        ) as call:
            state.return_value.acquire.side_effect = [False, True]
            result = self.run_review()
        self.assertEqual(result['model'], review.MODEL_PRIORITY[1])
        call.assert_called_once()
        state.return_value.success.assert_called_once_with(review.MODEL_PRIORITY[1])

    def test_all_models_cooling_down_does_not_call_gemini(self):
        with patch.object(review, 'ModelState') as state, patch.object(review, 'call_gemini_review') as call:
            state.return_value.acquire.return_value = False
            result = self.run_review()
        self.assertEqual(result['reason'], 'models_cooling_down')
        call.assert_not_called()
        self.mocks['post_review'].assert_not_called()

    def test_budget_reserves_time_for_github(self):
        with patch.object(review.time, 'monotonic', return_value=100), patch.object(
            review, 'call_gemini_review', return_value=review.ReviewResult(summary='OK'),
        ) as call:
            self.run_review()
        total_deadline = 100 + review.review_total_seconds()
        with patch.object(review.time, 'monotonic', return_value=100):
            self.assertEqual(call.call_args.kwargs['deadline'],
                             review.review_attempt_deadline(total_deadline, reserve_fallback=True))
        self.assertLess(call.call_args.kwargs['deadline'], total_deadline - 30)

    def test_unexpected_model_error_releases_recovery_lease(self):
        with patch.object(review, 'ModelState') as state, patch.object(
            review, 'call_gemini_review', side_effect=ValueError('bad JSON'),
        ):
            with self.assertRaises(ValueError):
                self.run_review()
        state.return_value.release.assert_called_once_with(review.MODEL_PRIORITY[0])
