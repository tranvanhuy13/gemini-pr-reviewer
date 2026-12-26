"""Shared admission control for webhook jobs; this is not a durable queue."""

import hashlib
import logging
import os
import uuid
from dataclasses import dataclass

import requests

logger = logging.getLogger(__name__)
DEDUP_SECONDS = 86400

# All keys share a Redis cluster hash tag. Admission, deduplication and capacity
# accounting must be one transaction, including rejected requests' receipts.
ADMIT = """
local now = tonumber(redis.call('TIME')[1])
if redis.call('EXISTS', KEYS[1]) == 1 then return {0, 0} end
redis.call('ZREMRANGEBYSCORE', KEYS[3], '-inf', now)
local active = redis.call('HGET', KEYS[2], 'comment')
if active then
  redis.call('SET', KEYS[1], 'pr_busy', 'EX', ARGV[4])
  return {2, tonumber(active)}
end
if redis.call('ZCARD', KEYS[3]) >= tonumber(ARGV[3]) then
  redis.call('SET', KEYS[1], 'busy', 'EX', ARGV[4])
  return {3, 0}
end
redis.call('SET', KEYS[1], 'accepted', 'EX', ARGV[4])
redis.call('HSET', KEYS[2], 'owner', ARGV[1], 'comment', ARGV[5])
redis.call('EXPIRE', KEYS[2], ARGV[2])
redis.call('ZADD', KEYS[3], now + tonumber(ARGV[2]), ARGV[1])
if redis.call('TTL', KEYS[3]) < tonumber(ARGV[2]) then
  redis.call('EXPIRE', KEYS[3], ARGV[2])
end
return {1, 0}
"""

# A background task can wait in the thread pool. Never start an expired owner;
# refresh its lease to cover the full configured execution budget from now.
START = """
local now = tonumber(redis.call('TIME')[1])
local expiry = tonumber(redis.call('ZSCORE', KEYS[2], ARGV[1]) or '0')
if redis.call('HGET', KEYS[1], 'owner') ~= ARGV[1] or expiry <= now then return 0 end
redis.call('EXPIRE', KEYS[1], ARGV[2])
redis.call('ZADD', KEYS[2], now + tonumber(ARGV[2]), ARGV[1])
if redis.call('TTL', KEYS[2]) < tonumber(ARGV[2]) then
  redis.call('EXPIRE', KEYS[2], ARGV[2])
end
return 1
"""

RELEASE = """
if redis.call('HGET', KEYS[1], 'owner') == ARGV[1] then
  redis.call('DEL', KEYS[1])
end
redis.call('ZREM', KEYS[2], ARGV[1])
return 1
"""


class AdmissionUnavailable(RuntimeError):
    """Configured shared storage cannot safely admit a job."""


@dataclass(frozen=True)
class Decision:
    status: str
    active_comment_id: int = 0


class JobAdmission:
    def __init__(self, repo: str, number: int, task: str, comment_id: int | None, budget: int):
        self.url = os.getenv('UPSTASH_REDIS_REST_URL', '').rstrip('/')
        self.token = os.getenv('UPSTASH_REDIS_REST_TOKEN', '')
        self.enabled = bool(self.url or self.token)
        self.comment_id = comment_id
        self.owner = uuid.uuid4().hex
        # Include token acquisition, reactions, progress cleanup and REST calls.
        # This lease is not a hard execution timeout or automatic job recovery.
        self.lease_seconds = budget + 120
        namespace = os.getenv('GWEN_JOB_NAMESPACE', 'gwen-jobs')
        scope = hashlib.sha256(namespace.encode()).hexdigest()[:24]
        prefix = f'{{gwen-jobs:{scope}}}:'
        self.receipt_key = f'{prefix}request:{repo.lower()}:{comment_id}'
        self.pr_key = f'{prefix}pr:{repo.lower()}:{number}:{task}'
        self.slots_key = prefix + 'active'

    def command(self, script: str, keys: list[str], *args: str):
        if not self.url.startswith('https://') or not self.token:
            raise AdmissionUnavailable('Incomplete Redis configuration')
        try:
            response = requests.post(
                self.url, json=['EVAL', script, len(keys), *keys, *args],
                headers={'Authorization': f'Bearer {self.token}'},
                timeout=(1, 2), allow_redirects=False,
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or payload.get('error') or 'result' not in payload:
                raise ValueError('Invalid admission response')
            return payload['result']
        except (requests.RequestException, ValueError, TypeError) as exc:
            # Do not log the URL, credentials, response body or exception text.
            raise AdmissionUnavailable('Shared admission storage unavailable') from exc

    def admit(self) -> Decision:
        if not self.enabled:
            return Decision('unmanaged')
        if type(self.comment_id) is not int or self.comment_id <= 0:
            raise AdmissionUnavailable('Missing request identity')
        try:
            limit = int(os.getenv('GWEN_JOB_MAX_CONCURRENCY', '2'))
        except ValueError as exc:
            raise AdmissionUnavailable('Invalid concurrency configuration') from exc
        if not 1 <= limit <= 100:
            raise AdmissionUnavailable('Invalid concurrency configuration')
        result = self.command(
            ADMIT, [self.receipt_key, self.pr_key, self.slots_key],
            self.owner, str(self.lease_seconds), str(limit), str(DEDUP_SECONDS), str(self.comment_id),
        )
        if (not isinstance(result, list) or len(result) != 2
                or any(type(item) is not int for item in result)
                or result[0] not in (0, 1, 2, 3) or result[1] < 0
                or (result[0] == 2 and result[1] == 0)
                or (result[0] != 2 and result[1] != 0)):
            raise AdmissionUnavailable('Invalid admission result')
        return Decision(('duplicate', 'accepted', 'pr_busy', 'busy')[result[0]], result[1])

    def start(self) -> bool:
        result = self.command(
            START, [self.pr_key, self.slots_key], self.owner, str(self.lease_seconds),
        )
        if type(result) is not int or result not in (0, 1):
            raise AdmissionUnavailable('Invalid lease result')
        return result == 1

    def release(self) -> None:
        try:
            self.command(RELEASE, [self.pr_key, self.slots_key], self.owner)
        except AdmissionUnavailable:
            logger.warning('Could not release job admission; lease will expire')
