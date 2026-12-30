"""Reaper: lease-driven recovery of lost workers, bounded auto-resume, stuck queued re-admit."""

from __future__ import annotations

import copy
import threading
import time

import pytest

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.checkpoint import configure_checkpoint_store
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.coding.runtime import configure_event_log
from am_dev_agent.adapters.dispatch.job_manifest import session_job_manifest
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.temporal.coordinator import InProcessCoordinator
from am_dev_agent.features.coordination import dispatch_loop, reaper
from am_dev_agent.features.coordination.dispatch_thread import DispatchThread
from am_dev_agent.shared import config

ANY_REPO = lambda _repo: True  # noqa: E731
OLD = 10_000.0  # seconds: far past every grace / age default


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "0")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_TEMPORAL_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_CHAT_MEMORY_SEED", "0")
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    for name in (
        "DEV_AGENT_REAP_GRACE_SEC", "DEV_AGENT_REAP_QUEUED_AGE_SEC",
        "DEV_AGENT_REAP_INTERVAL_SEC", "DEV_AGENT_MAX_AUTO_RESUMES",
        "DEV_AGENT_AUTO_RESUME_MAX", "DEV_AGENT_LEASE_TTL_SEC",
    ):
        monkeypatch.delenv(name, raising=False)
    events, cps = MemEvents(), MemCheckpoints()
    configure_event_log(events)
    configure_checkpoint_store(cps)
    yield
    configure_event_log(None)
    configure_checkpoint_store(None)


class MemEvents:
    rows: dict[str, list[dict]]

    def __init__(self) -> None:
        self.rows = {}
        MemEvents.last = self

    def append(self, session_id, event):
        self.rows.setdefault(session_id, []).append(dict(event))
        return len(self.rows[session_id]) - 1

    def read(self, session_id, *, after=0):
        return self.rows.get(session_id, [])[after:]

    def count(self, session_id):
        return len(self.rows.get(session_id, []))


class MemCheckpoints:
    def __init__(self) -> None:
        self.data: dict[str, dict] = {}
        MemCheckpoints.last = self

    def write(self, session_id, data):
        self.data[session_id] = dict(data)

    def read(self, session_id):
        return self.data.get(session_id)


class FakeRuntime:
    def __init__(self) -> None:
        self.spawned: list[str] = []
        self.on_ask = None
        self.on_exit = None

    def can_spawn(self, backend):
        return True

    def spawn(self, session, **kw):
        self.spawned.append(session.id)
        return object()

    def is_alive(self, session_id):
        return False

    def cancel(self, session_id):
        pass


def _session(sid: str, *, status: str = "running", age: float = OLD, **kw) -> CodingSession:
    now = time.time()
    base = dict(
        id=sid, backend="codex", task="add the thing", status=status, requester="t",
        created_at=now - age, updated_at=now - age, repo="am-x", slug="the-thing",
        branch="feature/the-thing",
    )
    base.update(kw)
    return CodingSession(**base)


def _put(store, session: CodingSession) -> None:
    """Store a session keeping its (old) updated_at, which patch/put would otherwise keep."""
    store.put(session)
    stored = store.get(session.id)
    stored.updated_at = session.updated_at


def _world(tmp_path, *, max_parallel: int = 8):
    store = MemorySessionStore()
    queue = GlobalSpawnQueue(max_parallel=max_parallel)
    lease = MemoryRepoLease(max_parallel=3)
    runtime = FakeRuntime()
    reg = CodingBackendRegistry(
        store=store, lease=lease, worktrees=GitWorktreeManager(root=tmp_path, enabled=False),
        temporal=InProcessCoordinator(), runtime=runtime, spawn_queue=queue,
    )
    return store, queue, lease, reg


def _events(sid: str) -> list[str]:
    return [e.get("type") for e in MemEvents.last.rows.get(sid, [])]


# ---------------------------------------------------------------- brief tests


def test_expired_lease_session_is_paused_and_requeued(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", priority=4))
    MemCheckpoints.last.write("s1", {"reason": "autosave", "wipCommit": "abc123", "todoOpen": ["x"]})
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == ["s1"]
    got = store.get("s1")
    assert got.status == "queued" and got.resume_count == 1 and got.pause_reason is None
    assert any("worker_lost" in line for line in got.logs)
    assert queue.contains("s1")
    item = queue.dequeue_ready(repo_occupant_ok=ANY_REPO)
    assert item.session_id == "s1" and item.priority == 4  # its own priority, not 0
    kinds = _events("s1")
    assert "worker_lost" in kinds and "paused" in kinds and "resumed" in kinds
    cp = MemCheckpoints.last.data["s1"]
    assert cp["reason"] == "worker_lost"  # the handoff must not say "stopped: autosave"
    assert cp["wipCommit"] == "abc123" and cp["todoOpen"] == ["x"]  # the rest is kept


def test_resume_cap_leaves_session_paused(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", resume_count=2))
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == ["s1"]
    got = store.get("s1")
    assert got.status == "paused" and got.pause_reason == "worker_lost"
    assert got.resume_count == 2
    assert not queue.contains("s1")
    assert "resume_exhausted" in _events("s1")
    assert any("resume_exhausted" in line for line in got.logs)


def test_live_lease_session_is_untouched(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1"))
    lease.acquire("am-x", "s1", owner="dev-agent-s1")
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == []
    got = store.get("s1")
    assert got.status == "running" and got.resume_count == 0
    assert _events("s1") == []


def test_remote_resume_does_not_require_local_worktree(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    gone = str(tmp_path / "pod-only" / "wt-the-thing")  # a worker pod path, never local
    _put(store, _session("s1", status="paused", pause_reason="worker_lost", worktree_path=gone))
    s = reg.resume_session("s1")
    assert s.status == "queued" and s.resume_count == 1
    assert queue.contains("s1")


def test_inprocess_dry_run_sessions_are_ignored(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "inprocess")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1"))

    def _boom(*_a, **_k):
        raise AssertionError("in-process mode must not use the reaper")

    monkeypatch.setattr(reaper, "reap_once", _boom)
    assert reg.recover_orphans() == []  # dry-run sessions never have a process
    assert store.get("s1").status == "running"
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "0")
    assert reg.recover_orphans() == ["s1"]  # today's rule: no grace, no lease check
    assert store.get("s1").status == "paused"


# ---------------------------------------------------------------- binding rules


@pytest.mark.parametrize("status", ["cancelled", "completed", "coding_done", "failed", "merged"])
def test_terminal_sessions_are_never_touched(tmp_path, status) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", status=status))
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == []
    got = store.get("s1")
    assert got.status == status and got.resume_count == 0 and got.pause_reason is None
    assert not queue.contains("s1")
    assert _events("s1") == []


def test_paused_session_is_not_resumed_by_the_reaper(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", status="paused", pause_reason="limit_hit"))
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == []
    assert store.get("s1").status == "paused" and not queue.contains("s1")


def test_grace_protects_a_worker_that_is_just_starting(tmp_path, monkeypatch) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", age=30))  # below the default 2 * 60 s
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == []
    assert store.get("s1").status == "running"
    monkeypatch.setenv("DEV_AGENT_REAP_GRACE_SEC", "10")
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == ["s1"]


def test_waiting_for_user_with_expired_lease_is_reaped(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", status="waiting_for_user"))
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == ["s1"]
    assert store.get("s1").status == "queued"


def test_repoless_session_uses_its_queue_slot_as_liveness(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", repo=None))
    queue.mark_running("s1")  # the worker keeps renewing its slot
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == []
    queue.mark_done("s1")  # slot expired
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == ["s1"]


def test_reap_frees_the_dead_workers_queue_slot(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path, max_parallel=1)
    _put(store, _session("s1", resume_count=5))
    queue.mark_running("s1")  # stale running slot of the dead worker
    reaper.reap_once(store, lease, reg, max_resumes=2)
    assert queue.stats()["running"] == 0


def test_stuck_queued_session_is_readmitted_with_its_priority(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", status="queued", priority=7))
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == ["s1"]
    item = queue.dequeue_ready(repo_occupant_ok=ANY_REPO)
    assert item.session_id == "s1" and item.priority == 7
    got = store.get("s1")
    assert got.status == "queued" and got.resume_count == 0
    assert any("re-admitted" in line for line in got.logs)


def test_queued_session_in_waiting_or_running_set_is_not_readmitted(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("w1", status="queued"))
    _put(store, _session("r1", status="queued"))
    queue.admit("w1", repo="am-x")
    queue.mark_running("r1")  # dequeued and launched; the Job has not claimed it yet
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == []
    assert queue.stats()["queued"] == 1 and queue.stats()["running"] == 1


def test_young_queued_session_is_not_readmitted(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", status="queued", age=30))
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == []
    assert not queue.contains("s1")


def test_queued_session_with_live_op_marker_is_readmitted(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", status="queued", op_running="rebase", op_seq=1,
                         op_started_at=time.time()))
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == ["s1"]
    assert queue.contains("s1")  # the dispatch loop defers it while the op runs


class _BarrierStore:
    """Both reapers read the same `running` list before either writes."""

    def __init__(self, inner, barrier) -> None:
        self._inner, self._barrier = inner, barrier

    def list(self, *, limit=50):
        rows = self._inner.list(limit=limit)
        self._barrier.wait(5)
        return rows

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_two_concurrent_reapers_resume_exactly_once(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1"))
    barrier = threading.Barrier(2)
    results: list[list[str]] = []

    def run() -> None:
        results.append(reaper.reap_once(_BarrierStore(store, barrier), lease, reg, max_resumes=2))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert sorted(len(r) for r in results) == [0, 1]
    got = store.get("s1")
    assert got.status == "queued" and got.resume_count == 1
    assert queue.stats()["queued"] == 1
    assert _events("s1").count("resumed") == 1


class _StaleListStore:
    def __init__(self, inner, rows) -> None:
        self._inner, self._rows = inner, rows

    def list(self, *, limit=50):
        return copy.deepcopy(self._rows)

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_stale_reaper_view_cannot_pause_the_resumed_run(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1"))
    stale = copy.deepcopy(store.list(limit=500))  # memory list() returns live objects
    assert reaper.reap_once(store, lease, reg, max_resumes=2) == ["s1"]
    assert store.claim("s1", from_status="queued", to_status="running")  # new worker
    assert reaper.reap_once(_StaleListStore(store, stale), lease, reg, max_resumes=2) == []
    got = store.get("s1")
    assert got.status == "running" and got.resume_count == 1


def test_store_or_lease_errors_never_reap(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1"))

    class DownLease(MemoryRepoLease):
        def occupants(self, repo):
            raise ConnectionError("redis down")

    assert reaper.reap_once(store, DownLease(), reg, max_resumes=2) == []
    assert store.get("s1").status == "running"


def test_recover_orphans_delegates_to_reaper_in_remote_mode(tmp_path, monkeypatch) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("old"))
    _put(store, _session("young", age=5))
    assert reg.recover_orphans() == ["old"]
    assert store.get("young").status == "running"


def test_reaper_config_defaults(monkeypatch) -> None:
    assert config.reap_interval_sec() == 15.0
    assert config.reap_grace_sec() == 120.0  # 2 * DEV_AGENT_LEASE_TTL_SEC
    monkeypatch.setenv("DEV_AGENT_LEASE_TTL_SEC", "30")
    assert config.reap_grace_sec() == 60.0
    assert config.reap_queued_age_sec() == 120.0
    assert config.max_auto_resumes() == 2
    monkeypatch.setenv("DEV_AGENT_MAX_AUTO_RESUMES", "5")
    assert config.max_auto_resumes() == 5
    monkeypatch.delenv("DEV_AGENT_MAX_AUTO_RESUMES")
    monkeypatch.setenv("DEV_AGENT_AUTO_RESUME_MAX", "7")  # the old name is not read
    assert config.max_auto_resumes() == 2


# ---------------------------------------------------------------- priority + owner wiring


def test_remote_start_records_priority_and_resume_keeps_it(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    s = reg.start_session(backend="codex", task="add the thing", requester="t",
                          repo="am-x", priority=3)
    assert store.get(s.id).priority == 3
    queue.mark_done(s.id)
    store.patch(s.id, {"status": "paused", "pause_reason": "limit_hit"})
    reg.resume_session(s.id)
    item = queue.dequeue_ready(repo_occupant_ok=ANY_REPO)
    assert item.session_id == s.id and item.priority == 3


class _Dispatcher:
    def __init__(self) -> None:
        self.launched: list[CodingSession] = []

    def launch(self, session):
        self.launched.append(session)

    def launch_mirror(self, repo):
        pass


class _Source:
    def has(self, repo):
        return True


def test_dispatch_loop_takes_the_lease_with_a_worker_owner(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", status="queued", resume_count=1))
    queue.admit("s1", repo="am-x")
    disp = _Dispatcher()
    assert dispatch_loop.run_once(queue, lease, store, disp, _Source()) == 1
    got = store.get("s1")
    assert got.worker_id == "am-dev-agent-codex-s1-r1"  # the Job name (starts with the CLI): one owner per run
    assert disp.launched[0].worker_id == got.worker_id
    (rec,) = lease.occupants("am-x")
    assert rec.session_id == "s1" and rec.owner == got.worker_id
    env = {
        e["name"]: e.get("value")
        for e in session_job_manifest(got)["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert env["DEV_AGENT_WORKER_ID"] == got.worker_id


def test_stale_worker_owner_cannot_renew_after_new_owner_acquired() -> None:
    lease = MemoryRepoLease(max_parallel=3)
    lease.acquire("am-x", "s1", owner="dev-agent-s1")
    lease.release("am-x", "s1", owner="dev-agent-s1")  # expired, in Redis terms
    lease.acquire("am-x", "s1", owner="dev-agent-s1-r1")  # the resumed run
    assert lease.renew("am-x", "s1", owner="dev-agent-s1") is False
    lease.release("am-x", "s1", owner="dev-agent-s1")  # stale release: a no-op
    assert lease.renew("am-x", "s1", owner="dev-agent-s1-r1") is True


# ---------------------------------------------------------------- background thread


def test_dispatch_thread_runs_the_reaper_and_survives_its_errors() -> None:
    ticks, reaps = threading.Event(), []
    done = threading.Event()

    def reap():
        reaps.append(1)
        if len(reaps) >= 3:
            done.set()
        raise RuntimeError("reaper blew up")

    thread = DispatchThread(lambda: ticks.set() or 0, interval_sec=0.01,
                            reap=reap, reap_interval_sec=0.01)
    thread.start()
    assert done.wait(5), "reaper must keep running after an error"
    assert thread.is_alive() and ticks.is_set()
    thread.stop()
    assert not thread.is_alive()


# ---------------------------------------------------------------- lost segments


def test_a_reaped_run_has_a_partial_cost(tmp_path) -> None:
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", cost_usd=1.0, resume_count=2))  # at the cap: no resume
    reaper.reap_once(store, lease, reg, max_resumes=2)
    got = store.get("s1")
    assert got.status == "paused" and got.cost_usd == 1.0 and got.cost_partial is True


def test_a_recovered_orphan_has_a_partial_cost(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "inprocess")
    store, queue, lease, reg = _world(tmp_path)
    _put(store, _session("s1", cost_usd=1.0))
    assert reg.recover_orphans() == ["s1"]
    got = store.get("s1")
    assert got.cost_usd == 1.0 and got.cost_partial is True
