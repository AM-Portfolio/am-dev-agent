"""Redis client (optional extra: pip install .[redis])."""

from __future__ import annotations

from am_dev_agent.shared.config import redis_url

KEY_PREFIX = "dev-agent:"


def redis_client():
    import redis

    url = redis_url()
    if not url:
        raise RuntimeError("DEV_AGENT_REDIS_URL or DEV_AGENT_REDIS_HOST is not set")
    return redis.Redis.from_url(url, decode_responses=True)
