"""Wakeups for event readers. Carries only the idx, never the payload.

Readers always fetch rows from the event log, so losing a wakeup (Redis down,
timeout) delays delivery but can never lose or reorder events.
"""

from __future__ import annotations

import time
from typing import Protocol

from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("event_log.live")

CHANNEL_PREFIX = "dev-agent:events:"


class LiveEvents(Protocol):
    def publish(self, session_id: str, idx: int) -> None: ...

    def wait(self, session_id: str, timeout: float) -> bool:
        """Block until something may have changed (True) or the timeout passes (False)."""
        ...


class PollingLiveEvents:
    """Sleep-based fallback (fs mode): wake every 0.5s at most."""

    def publish(self, session_id: str, idx: int) -> None:
        return None

    def wait(self, session_id: str, timeout: float) -> bool:
        time.sleep(max(0.0, min(timeout, 0.5)))
        return True


class RedisLiveEvents:
    def __init__(self, client=None) -> None:
        self._client = client

    def _redis(self):
        if self._client is None:
            from am_dev_agent.shared.redis_client import redis_client

            self._client = redis_client()
        return self._client

    def publish(self, session_id: str, idx: int) -> None:
        try:
            self._redis().publish(CHANNEL_PREFIX + session_id, str(idx))
        except Exception as exc:  # the row is already committed; readers will catch up
            log.warning("live publish failed session=%s: %s", session_id, exc)

    def wait(self, session_id: str, timeout: float) -> bool:
        pubsub = self._redis().pubsub(ignore_subscribe_messages=True)
        try:
            pubsub.subscribe(CHANNEL_PREFIX + session_id)
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                if pubsub.get_message(timeout=min(remaining, 1.0)) is not None:
                    return True
        finally:
            try:
                pubsub.close()
            except Exception:
                pass
