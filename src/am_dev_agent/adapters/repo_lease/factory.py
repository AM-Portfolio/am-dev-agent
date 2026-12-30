"""Build the repo lease from DEV_AGENT_LEASE (memory | redis)."""

from __future__ import annotations

from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease, RepoLeasePort
from am_dev_agent.shared.config import lease_mode, lease_ttl_sec

_LEASE_TIMEOUT_SEC = 2.0  # a Redis outage must surface in seconds, not hang a session


def build_repo_lease() -> RepoLeasePort:
    if lease_mode() == "redis":
        from am_dev_agent.adapters.repo_lease.redis import RedisRepoLease
        from am_dev_agent.shared.redis_client import redis_client

        client = redis_client(
            connect_timeout=_LEASE_TIMEOUT_SEC, socket_timeout=_LEASE_TIMEOUT_SEC
        )
        return RedisRepoLease(client, ttl_sec=lease_ttl_sec())
    return MemoryRepoLease()
