"""SSE generator driven directly with fakes (no HTTP, no sleeps beyond ms)."""

from __future__ import annotations

import asyncio
import json
import threading
import time

from am_dev_agent.adapters.event_log.live import PollingLiveEvents
from am_dev_agent.features.sessions.sse import sse_frames


class Store:
    def __init__(self, n: int = 0) -> None:
        self.rows = [{"n": i} for i in range(n)]
        self.lock = threading.Lock()

    def add(self, k: int) -> None:
        with self.lock:
            start = len(self.rows)
            self.rows += [{"n": start + i} for i in range(k)]

    def read(self, after: int) -> list[dict]:
        with self.lock:
            return self.rows[after:]


async def _never() -> bool:
    return False


async def _collect(store, live, after, *, want: int, idle_sec=3.0, keepalive_sec=15.0):
    out: list[str] = []
    async for frame in sse_frames(
        read=store.read, live=live, session_id="s1", after=after,
        disconnected=_never, idle_sec=idle_sec, keepalive_sec=keepalive_sec,
    ):
        out.append(frame)
        if sum(f.startswith("data: ") for f in out) >= want:
            break
    return out


def _ns(frames):
    return [json.loads(f[6:])["n"] for f in frames if f.startswith("data: ")]


def test_stream_has_no_gap_or_duplicate_when_events_arrive_while_waiting():
    store = Store(5)
    threading.Timer(0.1, store.add, (3,)).start()
    frames = asyncio.run(_collect(store, PollingLiveEvents(), 3, want=5))
    assert _ns(frames) == [3, 4, 5, 6, 7]


def test_reconnect_after_5_yields_only_new_events():
    store = Store(8)
    frames = asyncio.run(_collect(store, PollingLiveEvents(), 5, want=3))
    assert _ns(frames) == [5, 6, 7]


class QueuedSub:
    def __init__(self) -> None:
        self.sem = threading.Semaphore(0)
        self.closed = False

    def wait(self, timeout: float) -> bool:
        return self.sem.acquire(timeout=timeout)

    def close(self) -> None:
        self.closed = True


class QueuedLive:
    max_wait = 15.0

    def __init__(self) -> None:
        self.sub = QueuedSub()

    def publish(self, session_id, idx):
        self.sub.sem.release()

    def subscribe(self, session_id):
        return self.sub


def test_publish_between_read_and_wait_is_not_missed():
    live = QueuedLive()
    store = Store(0)
    calls = {"n": 0}
    real_read = store.read

    def racy_read(after):
        calls["n"] += 1
        rows = real_read(after)
        if calls["n"] == 1:  # an append + publish lands right after the first read
            store.add(1)
            live.publish("s1", 0)
        return rows

    store.read = racy_read
    t0 = time.monotonic()
    frames = asyncio.run(_collect(store, live, 0, want=1))
    assert _ns(frames) == [0]
    assert time.monotonic() - t0 < 0.5
    assert live.sub.closed


def test_stream_stops_on_idle_and_closes_subscription():
    live = QueuedLive()
    frames = asyncio.run(_collect(Store(0), live, 0, want=1, idle_sec=0.2))
    assert frames == []
    assert live.sub.closed


def test_keepalive_comment_when_silent():
    frames = asyncio.run(
        _collect(Store(0), PollingLiveEvents(), 0, want=1, idle_sec=0.3, keepalive_sec=0.0)
    )
    assert ": keepalive\n\n" in frames


def test_stream_stops_and_closes_on_disconnect():
    live = QueuedLive()

    async def gone() -> bool:
        return True

    async def run():
        return [f async for f in sse_frames(
            read=Store(0).read, live=live, session_id="s1", after=0,
            disconnected=gone, idle_sec=5.0)]

    assert asyncio.run(run()) == []
    assert live.sub.closed


def test_subscribe_happens_before_first_read():
    order: list[str] = []

    class Live(QueuedLive):
        def subscribe(self, session_id):
            order.append("subscribe")
            return super().subscribe(session_id)

    def read(after):
        order.append("read")
        return []

    live = Live()

    async def run():
        return [f async for f in sse_frames(
            read=read, live=live, session_id="s1", after=0,
            disconnected=_never, idle_sec=0.0)]

    asyncio.run(run())
    assert order[:2] == ["subscribe", "read"]
