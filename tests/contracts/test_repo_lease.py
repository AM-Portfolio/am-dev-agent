"""Contract: MemoryRepoLease and RedisRepoLease behave the same (redis variant needs the container)."""

from __future__ import annotations

import os
import threading
import time

import pytest

from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.shared.errors import BadRequestError


def _redis_lease(client, **kw):
    from am_dev_agent.adapters.repo_lease.redis import RedisRepoLease

    return RedisRepoLease(client, **kw)


@pytest.fixture(params=["memory", "redis"])
def make_lease(request):
    if request.param == "memory":
        return lambda ttl_sec=None, max_parallel=3: MemoryRepoLease(max_parallel=max_parallel)
    client = request.getfixturevalue("redis_fixture")
    return lambda ttl_sec=None, max_parallel=3: _redis_lease(
        client, ttl_sec=ttl_sec, max_parallel=max_parallel
    )


@pytest.fixture
def redis_lease_factory(redis_fixture):
    return lambda ttl_sec=None, max_parallel=3: _redis_lease(
        redis_fixture, ttl_sec=ttl_sec, max_parallel=max_parallel
    )


def test_cap_is_enforced(make_lease):
    lease = make_lease(max_parallel=2)
    lease.acquire("r", "a")
    lease.acquire("r", "b")
    with pytest.raises(BadRequestError):
        lease.acquire("r", "c")
    assert len(lease.occupants("r")) == 2


def test_acquire_is_idempotent_for_same_session(make_lease):
    lease = make_lease(max_parallel=1)
    first = lease.acquire("r", "a")
    second = lease.acquire("r", "a")
    assert second.session_id == "a" and second.repo == "r"
    assert second.acquired_at == pytest.approx(first.acquired_at, abs=1e-3)
    assert len(lease.occupants("r")) == 1


def test_release_frees_slot(make_lease):
    lease = make_lease(max_parallel=1)
    lease.acquire("r", "a")
    lease.release("r", "a")
    assert lease.occupants("r") == []
    lease.acquire("r", "b")
    assert [o.session_id for o in lease.occupants("r")] == ["b"]


def test_renew_true_while_held(make_lease):
    lease = make_lease()
    lease.acquire("r", "a")
    assert lease.renew("r", "a") is True
    assert lease.renew("r", "never-held") is False


def test_acquire_empty_repo_raises(make_lease):
    with pytest.raises(BadRequestError, match="repo required for lease"):
        make_lease().acquire("  ", "a")


def test_all_occupants_lists_every_repo(make_lease):
    lease = make_lease()
    lease.acquire("r1", "a")
    lease.acquire("r2", "b")
    lease.acquire("r2", "c")
    got = sorted((o.repo, o.session_id) for o in lease.all_occupants())
    assert got == [("r1", "a"), ("r2", "b"), ("r2", "c")]


def test_expired_lease_is_not_an_occupant(redis_lease_factory):
    lease = redis_lease_factory(ttl_sec=1, max_parallel=1)
    lease.acquire("r", "a")
    time.sleep(1.2)
    assert lease.occupants("r") == []
    assert lease.all_occupants() == []
    lease.acquire("r", "b")  # slot is free again despite cap 1


def test_renew_returns_false_after_expiry(redis_lease_factory):
    lease = redis_lease_factory(ttl_sec=1)
    lease.acquire("r", "a")
    time.sleep(1.2)
    assert lease.renew("r", "a") is False


def test_renew_extends_expiry(redis_lease_factory):
    lease = redis_lease_factory(ttl_sec=2)
    lease.acquire("r", "a")
    time.sleep(1.2)
    assert lease.renew("r", "a") is True
    time.sleep(1.2)  # past the original expiry, inside the renewed one
    assert [o.session_id for o in lease.occupants("r")] == ["a"]


def test_two_clients_cannot_exceed_cap(redis_fixture):
    import redis

    url = os.environ["DEV_AGENT_TEST_REDIS_URL"]
    results: list[str] = []
    barrier = threading.Barrier(10)

    def worker(i: int) -> None:
        client = redis.Redis.from_url(url, decode_responses=True)  # own client per thread
        lease = _redis_lease(client, max_parallel=3)
        barrier.wait()
        try:
            lease.acquire("race", f"s{i}")
            results.append("ok")
        except BadRequestError:
            results.append("full")
        finally:
            client.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("ok") == 3
    assert results.count("full") == 7
    assert len(_redis_lease(redis_fixture).occupants("race")) == 3


def test_error_messages_match_between_implementations(redis_lease_factory):
    messages = []
    for lease in (MemoryRepoLease(max_parallel=1), redis_lease_factory(max_parallel=1)):
        lease.acquire("r", "a")
        with pytest.raises(BadRequestError) as full:
            lease.acquire("r", "b")
        with pytest.raises(BadRequestError) as empty:
            lease.acquire("", "b")
        messages.append((str(full.value), str(empty.value)))
    assert messages[0] == messages[1]
    assert "repo lease full for r: 1/1 sessions" in messages[0][0]


def test_redis_down_acquire_raises_but_release_and_renew_do_not():
    redis = pytest.importorskip("redis")

    from am_dev_agent.adapters.repo_lease.redis import RedisRepoLease

    # 10.255.255.1 is unroutable; the 1s timeouts bound the test.
    client = redis.Redis(
        host="10.255.255.1", port=6379, socket_connect_timeout=1, socket_timeout=1
    )
    lease = RedisRepoLease(client, max_parallel=3)
    with pytest.raises(redis.exceptions.RedisError):
        lease.acquire("r", "a")
    lease.release("r", "a")  # swallowed
    assert lease.renew("r", "a") is False


def test_owner_guards_renew_and_release(make_lease):
    lease = make_lease()
    lease.acquire("r", "s", owner="w1")
    assert lease.renew("r", "s", owner="w1") is True
    assert lease.renew("r", "s", owner="w0") is False
    lease.release("r", "s", owner="w0")  # not the owner: no-op
    assert [o.session_id for o in lease.occupants("r")] == ["s"]
    assert lease.occupants("r")[0].owner == "w1"
    lease.acquire("r", "s", owner="w1")  # idempotent for the same owner
    with pytest.raises(BadRequestError):
        lease.acquire("r", "s", owner="w2")  # another run of the same session
    assert lease.renew("r", "s") is True  # owner None: unchecked (backwards compatible)
    lease.release("r", "s", owner="w1")
    assert lease.occupants("r") == []


def test_lease_without_owner_still_works(make_lease):
    lease = make_lease()
    lease.acquire("r", "s")
    assert lease.occupants("r")[0].owner is None
    assert lease.renew("r", "s") is True
    lease.release("r", "s")
    assert lease.occupants("r") == []


def test_stale_owner_cannot_renew_after_expiry_and_new_owner(redis_lease_factory):
    lease = redis_lease_factory(ttl_sec=1)
    lease.acquire("r", "s", owner="old")
    time.sleep(1.2)
    lease.acquire("r", "s", owner="new")  # expired: the new run takes it
    assert lease.renew("r", "s", owner="old") is False
    lease.release("r", "s", owner="old")
    assert lease.renew("r", "s", owner="new") is True
    assert lease.occupants("r")[0].owner == "new"
