"""Redis client (optional extra: pip install .[redis])."""

from __future__ import annotations

import os

from am_dev_agent.shared.config import redis_url

KEY_PREFIX = os.environ.get("DEV_AGENT_REDIS_KEY_PREFIX", "dev-agent:").strip() or "dev-agent:"


def redis_client(*, connect_timeout: float | None = None, socket_timeout: float | None = None):
    """Timeouts default to none; fire-and-forget callers (publish) should set them."""
    import redis

    url = redis_url()
    if not url:
        raise RuntimeError("DEV_AGENT_REDIS_URL or DEV_AGENT_REDIS_HOST is not set")
    return redis.Redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=connect_timeout,
        socket_timeout=socket_timeout,
    )
