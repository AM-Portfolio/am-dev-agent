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
    threading.Timer(0.05, live.publish, ("s1", 0)).start()
    t0 = time.monotonic()
    assert live.wait("s1", 1.0) is True
    assert time.monotonic() - t0 < 0.5


def test_wait_times_out_false(live):
    t0 = time.monotonic()
    assert live.wait("s1", 0.3) is False
    assert 0.25 <= time.monotonic() - t0 < 1.0


def test_wait_ignores_other_sessions(live):
    threading.Timer(0.05, live.publish, ("other", 0)).start()
    assert live.wait("s1", 0.3) is False


def test_reconnect_with_after_has_no_gap_or_duplicate(pg_log, live):
    for n in range(5):
        pg_log.append("s1", {"type": "x", "n": n})
    seen = [r["n"] for r in pg_log.read("s1", after=3)]
    cursor = 3 + len(seen)

    def more():
        time.sleep(0.05)
        for n in range(5, 8):
            pg_log.append("s1", {"type": "x", "n": n})

    t = threading.Thread(target=more)
    t.start()
    deadline = time.monotonic() + 5
    while len(seen) < 5 and time.monotonic() < deadline:
        live.wait("s1", 0.2)
        batch = pg_log.read("s1", after=cursor)
        seen += [r["n"] for r in batch]
        cursor += len(batch)
    t.join()
    assert seen == [3, 4, 5, 6, 7]


def test_publish_failure_does_not_fail_append(pg_pool_fixture):
    class Broken:
        def publish(self, session_id, idx):
            raise RuntimeError("redis down")

        def wait(self, session_id, timeout):
            return False

    migrate(pg_pool_fixture)
    log = PgEventLog(pg_pool_fixture, Broken())
    assert log.append("s1", {"type": "x"}) == 0
    assert log.count("s1") == 1


def test_redis_publish_swallows_errors():
    class Down:
        def publish(self, *a):
            raise ConnectionError("down")

    RedisLiveEvents(Down()).publish("s1", 0)  # must not raise


def test_polling_wait_returns_true_quickly():
    t0 = time.monotonic()
    assert PollingLiveEvents().wait("s1", 5.0) is True
    assert time.monotonic() - t0 < 1.0
