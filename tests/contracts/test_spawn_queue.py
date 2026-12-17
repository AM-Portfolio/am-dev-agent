"""Contract: GlobalSpawnQueue (memory) and RedisSpawnQueue behave the same."""

from __future__ import annotations

import threading
import time

import pytest

from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.shared.errors import BadRequestError

ANY_REPO = lambda _repo: True  # noqa: E731


def _redis_queue(client, **kw):
    from am_dev_agent.adapters.queue.redis_queue import RedisSpawnQueue

    return RedisSpawnQueue(client, **kw)


@pytest.fixture(params=["memory", "redis"])
def make_queue(request):
    if request.param == "memory":
        return lambda max_parallel=8, max_depth=100, ttl_sec=None: GlobalSpawnQueue(
            max_parallel=max_parallel, max_depth=max_depth
        )
    client = request.getfixturevalue("redis_fixture")
    return lambda max_parallel=8, max_depth=100, ttl_sec=None: _redis_queue(
        client, max_parallel=max_parallel, max_depth=max_depth, ttl_sec=ttl_sec
    )


def _drain(q) -> list[str]:
    out = []
    while (item := q.dequeue_ready(repo_occupant_ok=ANY_REPO)) is not None:
        out.append(item.session_id)
    return out


def test_fifo_within_priority(make_queue):
    q = make_queue()
    for s in ("a", "b", "c"):
        q.admit(s, repo="r")
        time.sleep(0.002)
    assert _drain(q) == ["a", "b", "c"]


def test_priority_jumps_queue(make_queue):
    q = make_queue()
    q.admit("a", repo="r")
    time.sleep(0.002)
    q.admit("b", repo="r")
    time.sleep(0.002)
    q.admit("hot", repo="r", priority=5)
    assert _drain(q) == ["hot", "a", "b"]


def test_global_cap_blocks_dequeue(make_queue):
    q = make_queue(max_parallel=1)
    q.admit("a", repo="r")
    q.admit("b", repo="r")
    first = q.dequeue_ready(repo_occupant_ok=ANY_REPO)
    assert first is not None
    assert q.dequeue_ready(repo_occupant_ok=ANY_REPO) is None
    q.mark_done(first.session_id)
    assert q.dequeue_ready(repo_occupant_ok=ANY_REPO) is not None


def test_repo_not_ok_is_skipped_not_lost(make_queue):
    q = make_queue()
    q.admit("busy", repo="blocked")
    time.sleep(0.002)
    q.admit("free", repo="open")
    got = q.dequeue_ready(repo_occupant_ok=lambda r: r != "blocked")
    assert got is not None and got.session_id == "free"
    assert q.dequeue_ready(repo_occupant_ok=lambda r: r != "blocked") is None
    assert q.stats()["queued"] == 1
    later = q.dequeue_ready(repo_occupant_ok=ANY_REPO)
    assert later is not None and later.session_id == "busy"


def test_queue_full_rejects(make_queue):
    q = make_queue(max_depth=2)
    q.admit("a", repo="r")
    q.admit("b", repo="r")
    with pytest.raises(BadRequestError) as exc:
        q.admit("c", repo="r")
    assert "queue full (2) — retry later" in str(exc.value)


def test_stats_shape_matches(make_queue):
    q = make_queue()
    q.admit("a", repo="r")
    assert set(q.stats()) == {
        "queued", "running", "globalParallelMax", "queueMax", "etaMinutes", "diskOk",
    }


def test_admit_is_idempotent_for_waiting_session(redis_fixture):
    q = _redis_queue(redis_fixture, max_parallel=8, max_depth=100)
    first = q.admit("a", repo="r", priority=2)
    second = q.admit("a", repo="other", priority=9)
    assert (second.session_id, second.repo, second.priority) == ("a", "r", 2)
    assert second.enqueued_at == pytest.approx(first.enqueued_at, abs=1e-3)
    assert q.stats()["queued"] == 1


def test_two_consumers_never_get_same_item(redis_fixture):
    from am_dev_agent.adapters.queue.redis_queue import RedisSpawnQueue

    producer = RedisSpawnQueue(redis_fixture, max_parallel=1000, max_depth=1000)
    for i in range(20):
        producer.admit(f"s{i}", repo="r")
    barrier = threading.Barrier(10, timeout=10)
    got: list[str] = []
    lock = threading.Lock()

    def consume():
        import redis

        own = redis.Redis.from_url(
            _url(redis_fixture),
            decode_responses=True,
        )
        q = RedisSpawnQueue(own, max_parallel=1000, max_depth=1000)
        barrier.wait()
        while (item := q.dequeue_ready(repo_occupant_ok=ANY_REPO)) is not None:
            with lock:
                got.append(item.session_id)

    threads = [threading.Thread(target=consume) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(got) == 20 and len(set(got)) == 20


def _url(client) -> str:
    kw = client.connection_pool.connection_kwargs
    return f"redis://{kw['host']}:{kw['port']}/{kw.get('db', 0)}"


def test_expired_running_slot_is_reclaimed(redis_fixture):
    q = _redis_queue(redis_fixture, max_parallel=1, max_depth=10, ttl_sec=1)
    q.admit("a", repo="r")
    q.admit("b", repo="r")
    assert q.dequeue_ready(repo_occupant_ok=ANY_REPO).session_id == "a"
    assert q.dequeue_ready(repo_occupant_ok=ANY_REPO) is None
    time.sleep(1.3)
    assert q.stats()["running"] == 0
    assert q.dequeue_ready(repo_occupant_ok=ANY_REPO).session_id == "b"


def test_renew_running_keeps_slot(redis_fixture):
    q = _redis_queue(redis_fixture, max_parallel=1, max_depth=10, ttl_sec=2)
    q.admit("a", repo="r")
    q.admit("b", repo="r")
    q.dequeue_ready(repo_occupant_ok=ANY_REPO)
    for _ in range(3):
        time.sleep(0.8)
        assert q.renew_running("a") is True
    assert q.dequeue_ready(repo_occupant_ok=ANY_REPO) is None
    assert q.renew_running("ghost") is False


def test_depth_cap_holds_across_two_clients(redis_fixture):
    from am_dev_agent.adapters.queue.redis_queue import RedisSpawnQueue

    queues = [
        RedisSpawnQueue(redis_fixture, max_parallel=8, max_depth=5),
        RedisSpawnQueue(redis_fixture, max_parallel=8, max_depth=5),
    ]
    barrier = threading.Barrier(10, timeout=10)
    results: list[bool] = []
    lock = threading.Lock()

    def admit(i):
        barrier.wait()
        try:
            queues[i % 2].admit(f"s{i}", repo="r")
            ok = True
        except BadRequestError:
            ok = False
        with lock:
            results.append(ok)

    threads = [threading.Thread(target=admit, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert results.count(True) == 5 and results.count(False) == 5


def test_redis_down_behaviour():
    import redis

    q = _redis_queue(
        redis.Redis(host="10.255.255.1", port=6379, socket_connect_timeout=1, socket_timeout=1),
        max_parallel=3,
        max_depth=10,
    )
    with pytest.raises(redis.exceptions.RedisError):
        q.admit("a", repo="r")
    q.mark_done("a")  # swallowed
    assert q.renew_running("a") is False
    assert q.dequeue_ready(repo_occupant_ok=ANY_REPO) is None
