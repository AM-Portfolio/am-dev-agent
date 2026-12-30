"""Redis repo lease: per-repo ZSET of session -> expiry, one Lua script per mutation.

The clock is Redis TIME inside each script, so skew between pods cannot matter.
Keys: dev-agent:lease:<repo> (ZSET), dev-agent:lease-meta:<repo> (HASH session ->
acquired_at), dev-agent:lease-repos (SET of repos that may hold members),
dev-agent:lease-owner:<repo> (HASH session -> owner, the run holding it; absent = unowned).
An empty owner argument means "no owner": no check, as before owners existed.
"""

from __future__ import annotations

from am_dev_agent.adapters.repo_lease.memory import (
    LeaseRecord,
    lease_full_error,
    lease_owned_error,
)
from am_dev_agent.shared.config import lease_ttl_sec, repo_parallel_max
from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.shared.logging_setup import get_logger
from am_dev_agent.shared.redis_client import KEY_PREFIX

log = get_logger("repo_lease.redis")

_REPOS_KEY = f"{KEY_PREFIX}lease-repos"

# Shared prelude: now (seconds, float) from Redis; drop expired members, their meta and owner.
_PRELUDE = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local dead = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', now)
for _, m in ipairs(dead) do
  redis.call('HDEL', KEYS[2], m)
  redis.call('HDEL', KEYS[4], m)
end
if #dead > 0 then redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now) end
"""

# True when ARGV[i] (an owner, '' = none) may act on the lease of ARGV[1].
_OWNER_OK = """
local function owner_ok(owner)
  if owner == '' then return true end
  local held = redis.call('HGET', KEYS[4], ARGV[1])
  return (not held) or held == '' or held == owner
end
"""

# KEYS: lease, meta, repos, owner. ARGV: session, ttl, cap, repo, owner.
# Returns {1, acquired_at}, {0, held} when full, {-1, 0} when another owner holds it.
_ACQUIRE = _PRELUDE + _OWNER_OK + """
local exp = string.format('%.6f', now + tonumber(ARGV[2]))
if redis.call('ZSCORE', KEYS[1], ARGV[1]) then
  if not owner_ok(ARGV[5]) then return {-1, 0} end
  redis.call('ZADD', KEYS[1], exp, ARGV[1])
  if ARGV[5] ~= '' then redis.call('HSET', KEYS[4], ARGV[1], ARGV[5]) end
  return {1, redis.call('HGET', KEYS[2], ARGV[1]) or string.format('%.6f', now)}
end
local held = redis.call('ZCARD', KEYS[1])
if held >= tonumber(ARGV[3]) then return {0, held} end
local at = string.format('%.6f', now)
redis.call('ZADD', KEYS[1], exp, ARGV[1])
redis.call('HSET', KEYS[2], ARGV[1], at)
if ARGV[5] ~= '' then
  redis.call('HSET', KEYS[4], ARGV[1], ARGV[5])
else
  redis.call('HDEL', KEYS[4], ARGV[1])
end
redis.call('SADD', KEYS[3], ARGV[4])
return {1, at}
"""

# ARGV: session, repo, owner. Another owner's lease is left alone (returns 0).
_RELEASE = _OWNER_OK + """
if not owner_ok(ARGV[3]) then return 0 end
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('HDEL', KEYS[2], ARGV[1])
redis.call('HDEL', KEYS[4], ARGV[1])
if redis.call('ZCARD', KEYS[1]) == 0 then redis.call('SREM', KEYS[3], ARGV[2]) end
return 1
"""

# ARGV: session, ttl, owner. 1 when held (by this owner) and extended, 0 when lost,
# expired or held by another owner.
_RENEW = _PRELUDE + _OWNER_OK + """
if not redis.call('ZSCORE', KEYS[1], ARGV[1]) then return 0 end
if not owner_ok(ARGV[3]) then return 0 end
redis.call('ZADD', KEYS[1], string.format('%.6f', now + tonumber(ARGV[2])), ARGV[1])
return 1
"""

# ARGV: repo. Returns flat [session, acquired_at, owner, ...] of live members; prunes
# empty repos.
_OCCUPANTS = _PRELUDE + """
local out = {}
for _, m in ipairs(redis.call('ZRANGE', KEYS[1], 0, -1)) do
  out[#out + 1] = m
  out[#out + 1] = redis.call('HGET', KEYS[2], m) or '0'
  out[#out + 1] = redis.call('HGET', KEYS[4], m) or ''
end
if #out == 0 then redis.call('SREM', KEYS[3], ARGV[1]) end
return out
"""


class RedisRepoLease:
    def __init__(self, client, *, ttl_sec: int | None = None, max_parallel: int | None = None):
        import redis

        self._errors = redis.exceptions.RedisError
        self._ttl = ttl_sec if ttl_sec is not None else lease_ttl_sec()
        self._max = max_parallel
        self._acquire = client.register_script(_ACQUIRE)
        self._release = client.register_script(_RELEASE)
        self._renew = client.register_script(_RENEW)
        self._occupants = client.register_script(_OCCUPANTS)
        self._client = client

    @staticmethod
    def _keys(repo: str) -> list[str]:
        return [
            f"{KEY_PREFIX}lease:{repo}",
            f"{KEY_PREFIX}lease-meta:{repo}",
            _REPOS_KEY,
            f"{KEY_PREFIX}lease-owner:{repo}",
        ]

    def acquire(self, repo: str, session_id: str, owner: str | None = None) -> LeaseRecord:
        key = (repo or "").strip()
        if not key:
            raise BadRequestError("repo required for lease")
        cap = self._max if self._max is not None else repo_parallel_max()
        # Fail closed: a Redis error propagates, so no session starts without a slot.
        status, value = self._acquire(
            keys=self._keys(key), args=[session_id, self._ttl, cap, key, owner or ""]
        )
        if int(status) == 0:
            raise lease_full_error(key, int(value), cap)
        if int(status) == -1:
            raise lease_owned_error(key, session_id)
        return LeaseRecord(
            repo=key, session_id=session_id, acquired_at=float(value), owner=owner or None
        )

    def release(self, repo: str, session_id: str, owner: str | None = None) -> None:
        key = (repo or "").strip()
        try:
            self._release(keys=self._keys(key), args=[session_id, key, owner or ""])
        except self._errors:
            log.warning("lease release failed for %s/%s; it will expire", key, session_id)

    def renew(self, repo: str, session_id: str, owner: str | None = None) -> bool:
        key = (repo or "").strip()
        try:
            return bool(
                self._renew(keys=self._keys(key), args=[session_id, self._ttl, owner or ""])
            )
        except self._errors:
            log.warning("lease renew failed for %s/%s", key, session_id)
            return False

    def occupants(self, repo: str) -> list[LeaseRecord]:
        key = (repo or "").strip()
        flat = self._occupants(keys=self._keys(key), args=[key])
        return [
            LeaseRecord(
                repo=key, session_id=flat[i], acquired_at=float(flat[i + 1]),
                owner=flat[i + 2] or None,
            )
            for i in range(0, len(flat), 3)
        ]

    def all_occupants(self) -> list[LeaseRecord]:
        out: list[LeaseRecord] = []
        for repo in sorted(self._client.smembers(_REPOS_KEY)):
            out.extend(self.occupants(repo))
        return out
