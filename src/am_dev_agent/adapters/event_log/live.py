"""Wakeups for event readers. Carries only the idx, never the payload.

Readers always fetch rows from the event log, so losing a wakeup (Redis down,
timeout) delays delivery but can never lose or reorder events. Readers subscribe
BEFORE reading so a publish landing mid-read stays queued and wakes the next wait.
"""

from __future__ import annotations

import time
from typing import Protocol

from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("event_log.live")

CHANNEL_PREFIX = "dev-agent:events:"
_FALLBACK_POLL = 0.5


class LiveSubscription(Protocol):
    def wait(self, timeout: float) -> bool:
        """Block until a wakeup (True) or the timeout passes (False)."""
        ...

    def close(self) -> None: ...


class LiveEvents(Protocol):
    max_wait: float  # longest useful single wait, seconds

    def publish(self, session_id: str, idx: int) -> None: ...

    def subscribe(self, session_id: str) -> LiveSubscription: ...


class PollingSubscription:
    """Sleep-based: wakes every 0.5s at most, so readers re-read the log."""

    def wait(self, timeout: float) -> bool:
        time.sleep(max(0.0, min(timeout, _FALLBACK_POLL)))
        return True

    def close(self) -> None:
        return None


class PollingLiveEvents:
    max_wait = _FALLBACK_POLL

    def publish(self, session_id: str, idx: int) -> None:
        return None

    def subscribe(self, session_id: str) -> LiveSubscription:
        return PollingSubscription()


class RedisSubscription:
    def __init__(self, pubsub) -> None:
        self._pubsub = pubsub

    def wait(self, timeout: float) -> bool:
        try:
            return self._pubsub.get_message(timeout=max(0.0, timeout)) is not None
        except Exception as exc:  # Redis outage: degrade to polling the log
            log.warning("live wait failed: %s", exc)
            time.sleep(max(0.0, min(timeout, _FALLBACK_POLL)))
            return True

    def close(self) -> None:
        try:
            self._pubsub.close()
        except Exception:
            pass


class RedisLiveEvents:
    max_wait = 15.0

    def __init__(self, client=None, sub_client=None) -> None:
        self._client = client  # publishing: short socket timeouts
        self._sub_client = sub_client or client  # subscriptions: no read timeout

    def _pub(self):
        if self._client is None:
            from am_dev_agent.shared.redis_client import redis_client

            self._client = redis_client(connect_timeout=1.0, socket_timeout=1.0)
        return self._client

    def _sub(self):
        if self._sub_client is None:
            from am_dev_agent.shared.redis_client import redis_client

            self._sub_client = redis_client(connect_timeout=1.0)
        return self._sub_client

    def publish(self, session_id: str, idx: int) -> None:
        try:
            self._pub().publish(CHANNEL_PREFIX + session_id, str(idx))
        except Exception as exc:  # the row is already committed; readers will catch up
            log.warning("live publish failed session=%s: %s", session_id, exc)

    def subscribe(self, session_id: str) -> LiveSubscription:
        pubsub = None
        try:
            pubsub = self._sub().pubsub(ignore_subscribe_messages=False)
            pubsub.subscribe(CHANNEL_PREFIX + session_id)
            # Wait for the server's confirmation so no later publish is missed.
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                msg = pubsub.get_message(timeout=0.5)
                if msg is not None and msg.get("type") == "subscribe":
                    return RedisSubscription(_Filtered(pubsub))
            raise TimeoutError("no subscribe confirmation")
        except Exception as exc:
            log.warning("live subscribe failed session=%s: %s", session_id, exc)
            if pubsub is not None:
                try:
                    pubsub.close()
                except Exception:
                    pass
            return PollingSubscription()


class _Filtered:
    """get_message that ignores non-message frames, keeping the timeout budget."""

    def __init__(self, pubsub) -> None:
        self._p = pubsub

    def get_message(self, timeout: float):
        deadline = time.monotonic() + timeout
        while True:
            remaining = max(0.0, deadline - time.monotonic())
            msg = self._p.get_message(timeout=remaining)
            if msg is None:
                return None
            if msg.get("type") == "message":
                return msg
            if remaining <= 0:
                return None

    def close(self) -> None:
        self._p.close()
