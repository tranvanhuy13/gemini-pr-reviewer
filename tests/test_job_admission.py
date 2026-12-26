import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

import fakeredis
import requests

import app
from job_admission import AdmissionUnavailable, DEDUP_SECONDS, JobAdmission
import test_vercel_app


class SharedAdmissionFixture:
    def setUp(self):
        self.redis = fakeredis.FakeRedis(decode_responses=True)
        env = patch.dict(os.environ, {
            'UPSTASH_REDIS_REST_URL': 'https://redis.example',
            'UPSTASH_REDIS_REST_TOKEN': 'test-secret',
            'GWEN_JOB_NAMESPACE': 'test-jobs',
            'GWEN_JOB_MAX_CONCURRENCY': '2',
        })
        env.start()
        self.addCleanup(env.stop)
        transport = patch('job_admission.requests.post', side_effect=self.post)
        self.transport = transport.start()
        self.addCleanup(transport.stop)

    def post(self, url, **kwargs):
        self.assertEqual(url, 'https://redis.example')
        self.assertEqual(kwargs['timeout'], (1, 2))
        self.assertFalse(kwargs['allow_redirects'])
        result = self.redis.execute_command(*kwargs['json'])
        return Mock(json=Mock(return_value={'result': result}))

    def admission(self, comment=10, number=1, task='review', repo='owner/repo', budget=270):
        return JobAdmission(repo, number, task, comment, budget)


class SharedAdmissionTests(SharedAdmissionFixture, unittest.TestCase):
    def test_shared_capacity_includes_review_testcase_and_different_api_keys(self):
        first = self.admission()
        self.assertEqual(first.admit().status, 'accepted')
        with patch.dict(os.environ, {'GEMINI_API_KEY': 'another-key', 'VERCEL_ENV': 'preview'}):
            second = self.admission(11, task='testcase', budget=210)
            self.assertEqual(second.admit().status, 'accepted')
            self.assertEqual(self.admission(12, number=2).admit().status, 'busy')
        first.release()
        self.assertEqual(self.admission(13, number=2).admit().status, 'accepted')

    def test_pr_lock_links_to_active_request_and_rejected_receipt_is_deduplicated(self):
        first = self.admission()
        first.admit()
        rejected = self.admission(11, repo='OWNER/REPO')
        decision = rejected.admit()
        self.assertEqual((decision.status, decision.active_comment_id), ('pr_busy', 10))
        first.release()
        self.assertEqual(rejected.admit().status, 'duplicate')
        self.assertEqual(self.admission(12).admit().status, 'accepted')

    def test_duplicate_webhook_does_not_rerun_after_completion(self):
        first = self.admission()
        first.admit()
        first.release()
        self.assertEqual(self.admission().admit().status, 'duplicate')
        self.assertAlmostEqual(self.redis.ttl(first.receipt_key), DEDUP_SECONDS, delta=2)

    def test_busy_receipt_does_not_reserve_capacity_or_repeat_notice(self):
        with patch.dict(os.environ, {'GWEN_JOB_MAX_CONCURRENCY': '1'}):
            first = self.admission()
            first.admit()
            rejected = self.admission(11, number=2)
            self.assertEqual(rejected.admit().status, 'busy')
            self.assertFalse(self.redis.exists(rejected.pr_key))
            first.release()
            self.assertEqual(rejected.admit().status, 'duplicate')
            self.assertEqual(self.admission(12, number=2).admit().status, 'accepted')

    def test_concurrent_instances_never_admit_above_limit(self):
        barrier = threading.Barrier(12)

        def admit(number):
            instance = self.admission(comment=number + 10, number=number + 1)
            barrier.wait(timeout=10)
            return instance.admit().status

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(admit, range(12)))
        self.assertEqual(results.count('accepted'), 2)
        self.assertEqual(results.count('busy'), 10)

    def test_concurrent_redeliveries_admit_only_one_job(self):
        barrier = threading.Barrier(8)

        def admit(_):
            instance = self.admission()
            barrier.wait(timeout=10)
            return instance.admit().status

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(admit, range(8)))
        self.assertEqual(results.count('accepted'), 1)
        self.assertEqual(results.count('duplicate'), 7)

    def test_expired_owner_cannot_start_or_release_a_newer_pr_lock(self):
        first = self.admission()
        first.admit()
        # Deterministically simulate expiry without sleeping.
        self.redis.delete(first.pr_key)
        self.redis.zadd(first.slots_key, {first.owner: 0})
        second = self.admission(11)
        self.assertEqual(second.admit().status, 'accepted')
        self.assertFalse(first.start())
        first.release()
        self.assertEqual(self.redis.hget(second.pr_key, 'owner'), second.owner)
        self.assertIsNotNone(self.redis.zscore(second.slots_key, second.owner))
        self.assertEqual(self.admission(12).admit().status, 'pr_busy')

    def test_expired_slot_is_reclaimed_even_with_receipt_retained(self):
        with patch.dict(os.environ, {'GWEN_JOB_MAX_CONCURRENCY': '1'}):
            first = self.admission()
            first.admit()
            self.redis.zadd(first.slots_key, {first.owner: 0})
            self.assertFalse(first.start())
            self.assertEqual(self.admission(11, number=2).admit().status, 'accepted')
            self.assertEqual(self.admission().admit().status, 'duplicate')

    def test_start_refreshes_budget_and_short_jobs_do_not_shorten_global_ttl(self):
        long_job = self.admission(budget=3600)
        long_job.admit()
        short_job = self.admission(11, task='testcase', budget=210)
        short_job.admit()
        self.assertGreaterEqual(self.redis.ttl(short_job.slots_key), 3718)
        self.redis.expire(short_job.pr_key, 10)
        self.assertTrue(short_job.start())
        self.assertGreaterEqual(self.redis.ttl(short_job.pr_key), 328)
        self.assertGreaterEqual(self.redis.ttl(short_job.slots_key), 3718)

    def test_namespaces_isolate_different_quota_pools(self):
        self.admission().admit()
        with patch.dict(os.environ, {'GWEN_JOB_NAMESPACE': 'separate-quota'}):
            self.assertEqual(self.admission().admit().status, 'accepted')

    def test_no_redis_preserves_unmanaged_operation(self):
        with patch.dict(os.environ, {'UPSTASH_REDIS_REST_URL': '', 'UPSTASH_REDIS_REST_TOKEN': ''}):
            self.assertEqual(self.admission().admit().status, 'unmanaged')
        self.transport.assert_not_called()

    def test_partial_configuration_invalid_limit_and_missing_identity_fail_closed(self):
        for changes in (
            {'UPSTASH_REDIS_REST_URL': ''}, {'UPSTASH_REDIS_REST_TOKEN': ''},
            {'UPSTASH_REDIS_REST_URL': 'http://redis.example'},
            *({'GWEN_JOB_MAX_CONCURRENCY': value} for value in ('0', '-1', '101', 'bad', '2.5')),
        ):
            with self.subTest(changes=changes), patch.dict(os.environ, changes):
                with self.assertRaises(AdmissionUnavailable):
                    self.admission().admit()
        for comment in (None, 0, -1, True):
            with self.subTest(comment=comment), self.assertRaises(AdmissionUnavailable):
                self.admission(comment=comment).admit()
        self.transport.assert_not_called()

    def test_unavailable_or_malformed_storage_never_admits(self):
        self.transport.side_effect = requests.Timeout('secret must not reach logs')
        with self.assertRaises(AdmissionUnavailable):
            self.admission().admit()
        self.transport.side_effect = None
        for payload in ({'error': 'denied'}, {}, [], {'result': [True, 0]},
                        {'result': [99, 0]}, {'result': None}, {'result': [1]},
                        {'result': [2, 0]}, {'result': [1, 10]}):
            with self.subTest(payload=payload):
                self.transport.return_value = Mock(json=Mock(return_value=payload))
                with self.assertRaises(AdmissionUnavailable):
                    self.admission().admit()

    def test_release_outage_is_safe_and_lease_remains_bounded(self):
        first = self.admission()
        first.admit()
        self.transport.side_effect = requests.Timeout()
        with self.assertLogs('job_admission', level='WARNING'):
            first.release()
        self.assertGreater(self.redis.ttl(first.pr_key), 0)
        self.assertLessEqual(self.redis.ttl(first.pr_key), first.lease_seconds)


class WebhookAdmissionTests(SharedAdmissionFixture, unittest.TestCase):
    # Reuse the signed webhook fixture, not its inherited test cases.
    post_event = test_vercel_app.VercelAppTests.post_event
    review_payload = test_vercel_app.VercelAppTests.review_payload

    def setUp(self):
        super().setUp()
        from fastapi.testclient import TestClient
        self.client = TestClient(app.app)
        env = patch.dict(os.environ, {'GITHUB_WEBHOOK_SECRET': 'test-secret'})
        env.start()
        self.addCleanup(env.stop)

    def payload(self, command='@gw review', comment=456, number=1):
        payload = self.review_payload(command)
        payload['comment']['id'] = comment
        payload['issue']['number'] = number
        return payload

    def test_webhook_runs_once_and_releases_slot_on_success(self):
        with patch.object(app.github_app, '_handle_review_job') as job:
            response = self.post_event('issue_comment', self.payload())
            duplicate = self.post_event('issue_comment', self.payload())
        self.assertEqual(response.json()['status'], 'queued')
        self.assertEqual(duplicate.json()['status'], 'duplicate')
        job.assert_called_once_with('tranvanhuy13/gemini-pr-reviewer', 1, 123, 456)
        self.assertEqual(self.redis.zcard(self.admission().slots_key), 0)

    def test_webhook_releases_slot_after_handler_exception(self):
        with patch.object(app.github_app, '_handle_review_job', side_effect=RuntimeError('crashed')):
            with self.assertRaises(RuntimeError):
                self.post_event('issue_comment', self.payload())
        self.assertEqual(self.redis.zcard(self.admission().slots_key), 0)
        self.assertEqual(self.post_event('issue_comment', self.payload()).json()['status'], 'duplicate')

    def test_webhook_reports_busy_and_does_not_run_gemini_job(self):
        for status in ('pr_busy', 'busy'):
            with self.subTest(status=status):
                self.redis.flushall()
                with patch.dict(os.environ, {'GWEN_JOB_MAX_CONCURRENCY': '1'}):
                    active = JobAdmission('tranvanhuy13/gemini-pr-reviewer', 1, 'review', 100, 270)
                    active.admit()
                    with patch.object(app.github_app, '_handle_review_job') as job, patch.object(
                        app.github_app, '_handle_admission_notice',
                    ) as notice:
                        number = 1 if status == 'pr_busy' else 2
                        response = self.post_event('issue_comment', self.payload(number=number))
                        self.post_event('issue_comment', self.payload(number=number))
                self.assertEqual(response.json()['status'], status)
                job.assert_not_called()
                notice.assert_called_once()
                self.assertEqual(notice.call_args.args[-2:], (status, 100 if status == 'pr_busy' else 0))

    def test_review_and_testcase_share_webhook_capacity(self):
        with patch.dict(os.environ, {'GWEN_JOB_MAX_CONCURRENCY': '1'}):
            JobAdmission('other/repo', 1, 'review', 100, 270).admit()
            with patch.object(app.github_app, '_handle_testcase_job') as job, patch.object(
                app.github_app, '_handle_admission_notice',
            ):
                response = self.post_event('issue_comment', self.payload('@gw tc'))
        self.assertEqual(response.json()['status'], 'busy')
        job.assert_not_called()

    def test_testcase_runs_and_releases_its_slot(self):
        with patch.object(app.github_app, '_handle_testcase_job') as job:
            response = self.post_event('issue_comment', self.payload('@gw tc'))
        self.assertEqual(response.json()['status'], 'queued')
        job.assert_called_once()
        self.assertEqual(self.redis.zcard(self.admission().slots_key), 0)

    def test_storage_outage_returns_503_without_scheduling_any_job(self):
        self.transport.side_effect = requests.Timeout()
        with patch.object(app.github_app, '_handle_review_job') as job, patch.object(
            app.github_app, '_handle_admission_notice',
        ) as notice:
            response = self.post_event('issue_comment', self.payload())
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers['Retry-After'], '15')
        job.assert_not_called()
        notice.assert_not_called()

    def test_ambiguous_admission_is_not_reexecuted_on_redelivery(self):
        def lost_response(url, **kwargs):
            self.post(url, **kwargs)
            raise requests.Timeout()

        self.transport.side_effect = lost_response
        with patch.object(app.github_app, '_handle_review_job') as job:
            self.assertEqual(self.post_event('issue_comment', self.payload()).status_code, 503)
            self.transport.side_effect = self.post
            self.assertEqual(self.post_event('issue_comment', self.payload()).json()['status'], 'duplicate')
        job.assert_not_called()

    def test_expired_background_job_does_not_start_handler(self):
        admission = self.admission()
        admission.admit()
        self.redis.delete(admission.pr_key)
        handler = Mock()
        with patch.object(app.github_app, '_handle_admission_notice') as notice:
            app.github_app._run_admitted_job(handler, admission, 'owner/repo', 1, 123, 10, 'review')
        handler.assert_not_called()
        notice.assert_called_once()
        self.assertEqual(self.redis.zcard(admission.slots_key), 0)

    def test_start_storage_failure_does_not_start_handler(self):
        admission = self.admission()
        admission.admit()
        self.transport.side_effect = requests.Timeout()
        handler = Mock()
        with patch.object(app.github_app, '_handle_admission_notice') as notice:
            app.github_app._run_admitted_job(handler, admission, 'owner/repo', 1, 123, 10, 'review')
        handler.assert_not_called()
        notice.assert_called_once()

    def test_notices_link_request_and_explain_no_queue(self):
        for status in ('pr_busy', 'busy', 'expired'):
            with self.subTest(status=status), patch.object(
                app.github_app, '_get_installation_token', return_value='token',
            ), patch.object(app.github_app, '_react_to_mention'), patch.object(
                app.github_app, 'post_status_comment',
            ) as post:
                app.github_app._handle_admission_notice('owner/repo', 1, 123, 456, 'testcase', status, 100)
                self.assertEqual(post.call_args.kwargs['task'], 'testcase')
                self.assertEqual(post.call_args.args[4], 456)
                if status == 'pr_busy':
                    self.assertIn('#issuecomment-100', post.call_args.args[3])
                elif status == 'busy':
                    self.assertIn('không được xếp hàng', post.call_args.args[3])

    def test_unauthorized_webhook_never_contacts_redis(self):
        payload = self.payload()
        payload['sender']['login'] = 'unauthorized'
        self.assertEqual(self.post_event('issue_comment', payload).json()['status'], 'ignored')
        self.transport.assert_not_called()
