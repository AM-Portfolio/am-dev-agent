"""Live wakeups: Redis pub/sub carries only idx; the event log stays the source of truth."""

from __future__ import annotations

import threading
import time

import pytest

from am_dev_agent.adapters.event_log.live import PollingLiveEvents, RedisLiveEvents
from am_dev_agent.adapters.event_log.pg import PgEventLog
from am_dev_agent.shared.migrate import migrate


@pytest.fixture
def live(redis_fixture):
    return RedisLiveEvents(redis_fixture)


@pytest.fixture
def pg_log(pg_pool_fixture, live):
    migrate(pg_pool_fixture)
    return PgEventLog(pg_pool_fixture, live)


def test_wait_wakes_on_publish(live):
    sub = live.subscribe("s1")
    try:
        threading.Timer(0.05, live.publish, ("s1", 0)).start()
        t0 = time.monotonic()
        assert sub.wait(1.0) is True
        assert time.monotonic() - t0 < 0.5
    finally:
        sub.close()


def test_wait_times_out_false(live):
    sub = live.subscribe("s1")
    try:
        t0 = time.monotonic()
        assert sub.wait(0.3) is False
        assert 0.25 <= time.monotonic() - t0 < 1.0
    finally:
        sub.close()


def test_wait_ignores_other_sessions(live):
    sub = live.subscribe("s1")
    try:
        threading.Timer(0.05, live.publish, ("other", 0)).start()
        assert sub.wait(0.3) is False
    finally:
        sub.close()


def test_publish_between_subscribe_and_wait_wakes_immediately(live):
    sub = live.subscribe("s1")
    try:
        live.publish("s1", 0)  # lands before anyone is waiting
        t0 = time.monotonic()
        assert sub.wait(5.0) is True
        assert time.monotonic() - t0 < 0.2
    finally:
        sub.close()


def test_publish_failure_does_not_fail_append(pg_pool_fixture):
    class Broken:
        max_wait = 0.5

        def publish(self, session_id, idx):
            raise RuntimeError("redis down")

        def subscribe(self, session_id):
            raise RuntimeError("redis down")

    migrate(pg_pool_fixture)
    log = PgEventLog(pg_pool_fixture, Broken())
    assert log.append("s1", {"type": "x"}) == 0
    assert log.count("s1") == 1


def test_redis_publish_swallows_errors():
    class Down:
        def publish(self, *a):
            raise ConnectionError("down")

    RedisLiveEvents(Down()).publish("s1", 0)  # must not raise


def test_publish_to_unroutable_host_returns_fast(monkeypatch):
    monkeypatch.setenv("DEV_AGENT_REDIS_URL", "redis://10.255.255.1:6379/0")
    t0 = time.monotonic()
    RedisLiveEvents().publish("s1", 0)
    assert time.monotonic() - t0 < 2.5


def test_subscription_survives_pubsub_failure():
    class NoPubsub:
        def pubsub(self, **kw):
            raise ConnectionError("down")

    sub = RedisLiveEvents(NoPubsub()).subscribe("s1")
    t0 = time.monotonic()
    assert sub.wait(5.0) is True  # falls back to polling the log
    assert time.monotonic() - t0 < 0.6
    sub.close()


def test_get_message_failure_falls_back_to_polling():
    class BadPubsub:
        def subscribe(self, *a):
            pass

        def get_message(self, **kw):
            raise ConnectionError("down")

        def close(self):
            pass

    class C:
        def pubsub(self, **kw):
            return BadPubsub()

    sub = RedisLiveEvents(C()).subscribe("s1")
    t0 = time.monotonic()
    assert sub.wait(5.0) is True
    assert time.monotonic() - t0 < 0.6
    sub.close()


def test_polling_wait_returns_true_quickly():
    sub = PollingLiveEvents().subscribe("s1")
    t0 = time.monotonic()
    assert sub.wait(5.0) is True
    assert time.monotonic() - t0 < 1.0


def test_wait_falls_back_when_get_message_fails_after_confirmation():
    from am_dev_agent.adapters.event_log.live import PollingSubscription, RedisSubscription

    class Pubsub:
        def __init__(self):
            self.calls = 0

        def subscribe(self, *a):
            pass

        def get_message(self, **kw):
            self.calls += 1
            if self.calls == 1:
                return {"type": "subscribe"}
            raise ConnectionError("down")

        def close(self):
            pass

    class C:
        def pubsub(self, **kw):
            return Pubsub()

    sub = RedisLiveEvents(C()).subscribe("s1")
    assert isinstance(sub, RedisSubscription) and not isinstance(sub, PollingSubscription)
    t0 = time.monotonic()
    assert sub.wait(1.0) is True
    assert time.monotonic() - t0 < 0.7
