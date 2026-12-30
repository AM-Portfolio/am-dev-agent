"""Merge queue state must survive a reload from a store that returns copies, as Postgres does."""

from __future__ import annotations

import copy
import time

import pytest

from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.merge.manager import MergeManager, StubPrOpener
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.shared.errors import BadRequestError


class CopyStore(MemorySessionStore):
    """Nothing is saved unless it goes through put or patch."""

    def put(self, session):
        session.version += 1
        self._sessions[session.id] = copy.deepcopy(session)
        return session

    def get(self, session_id):
        return copy.deepcopy(self._sessions.get(session_id))

    def list(self, *, limit: int = 50):
        return copy.deepcopy(super().list(limit=limit))

    def patch(self, session_id, fields, **kw):
        return copy.deepcopy(super().patch(session_id, fields, **kw))


@pytest.fixture(params=["copy", "pg"])
def store(request):
    if request.param == "copy":
        return CopyStore()
    pool = request.getfixturevalue("pg_pool_fixture")
    from am_dev_agent.adapters.session_store.pg import PgSessionStore
    from am_dev_agent.shared.migrate import migrate

    migrate(pool)
    return PgSessionStore(pool)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")


def _session(sid: str, *, age: float = 0, **kw) -> CodingSession:
    now = time.time() - age
    base = dict(
        id=sid, backend="codex", task="t", status="coding_done", requester="t",
        created_at=now, updated_at=now, repo="am-x", branch=f"feat/{sid}",
        flags=["review_complete"], changed_files=["src/a.py"], touched_symbols=["pay"],
    )
    base.update(kw)
    return CodingSession(**base)


def _manager(store, *, opener=None, rebased=None) -> MergeManager:
    return MergeManager(
        store=store,
        tracker=ChangeTracker(),
        worktrees=GitWorktreeManager(),
        pr_opener=opener or StubPrOpener(),
        lease=MemoryRepoLease(),
        on_peer_rebase_required=(lambda a, b: rebased.append(b.id)) if rebased is not None else None,
    )


def test_enqueue_saves_merge_state_and_logs(store) -> None:
    store.put(_session("a"))
    out = _manager(store).enqueue("a")
    saved = store.get("a")
    assert saved.merge_state == out.merge_state == "awaiting_human_merge"
    assert saved.pr_url == out.pr_url
    assert saved.logs.count("entered merge queue") == 1


def test_blocked_enqueue_saves_blockers_and_peer_rebase_flag(store) -> None:
    rebased = []
    store.put(_session("old", age=60, merge_state="awaiting_human_merge"))
    store.put(_session("new"))
    _manager(store, rebased=rebased).enqueue("new")
    assert store.get("new").merge_state == "blocked_on_peers"
    assert store.get("new").peer_blockers == ["old"]
    assert "rebase_required" in store.get("old").flags
    assert rebased == ["old"]


def test_gate_refusal_saves_status_and_reason(store) -> None:
    store.put(_session("a", flags=[]))
    with pytest.raises(BadRequestError):
        _manager(store).enqueue("a")
    saved = store.get("a")
    assert saved.status == "review"
    assert any(line.startswith("review_gate") for line in saved.logs)


def test_failed_pr_open_does_not_leave_session_queued(store) -> None:
    class Failing(StubPrOpener):
        def open_pr(self, **kw):
            raise BadRequestError("gh pr create failed")

    store.put(_session("a"))
    with pytest.raises(BadRequestError):
        _manager(store, opener=Failing()).enqueue("a")
    assert store.get("a").merge_state is None


def test_cancel_during_pr_open_is_not_undone(store) -> None:
    store.put(_session("a"))

    class CancelMidway(StubPrOpener):
        def open_pr(self, **kw):
            store.patch("a", {"status": "cancelled"})
            return super().open_pr(**kw)

    out = _manager(store, opener=CancelMidway()).enqueue("a")
    saved = store.get("a")
    assert saved.status == out.status == "cancelled"
    assert saved.merge_state is None
    assert saved.pr_url


def test_human_merged_is_saved_and_unblocks_peers(store) -> None:
    rebased = []
    store.put(_session("a", merge_state="awaiting_human_merge", worktree_path="/w/a"))
    store.put(_session("b"))
    _manager(store, rebased=rebased).mark_human_merged("a", confirmed=True)
    saved = store.get("a")
    assert (saved.merge_state, saved.status, saved.worktree_path) == ("merged", "completed", None)
    assert "human merge recorded (confirmed)" in saved.logs
    assert "rebase_required" in store.get("b").flags
    assert rebased == ["b"]


def test_newer_peer_is_blocked_while_older_pr_is_opening(store) -> None:
    store.put(_session("old", age=60))
    store.put(_session("new"))

    class EnqueueNewMidway(StubPrOpener):
        def open_pr(self, **kw):
            _manager(store).enqueue("new")
            return super().open_pr(**kw)

    _manager(store, opener=EnqueueNewMidway()).enqueue("old")
    assert store.get("new").merge_state == "blocked_on_peers"
    assert store.get("old").merge_state == "awaiting_human_merge"


def test_worker_writes_during_pr_open_are_kept(store) -> None:
    store.put(_session("a", status="running"))

    class WorkerMidway(StubPrOpener):
        def open_pr(self, **kw):
            store.patch("a", {"status": "completed", "changed_files": ["new.py"]})
            return super().open_pr(**kw)

    _manager(store, opener=WorkerMidway()).enqueue("a")
    saved = store.get("a")
    assert (saved.status, saved.merge_state) == ("completed", "awaiting_human_merge")
    assert saved.changed_files == ["new.py"]


def test_human_merged_during_pr_open_stays_merged(store) -> None:
    store.put(_session("a", status="completed"))

    class MergedMidway(StubPrOpener):
        def open_pr(self, **kw):
            _manager(store).mark_human_merged("a", confirmed=True)
            return super().open_pr(**kw)

    _manager(store, opener=MergedMidway()).enqueue("a")
    assert store.get("a").merge_state == "merged"


def test_flag_added_during_local_rebase_is_kept(store, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "local")
    store.put(_session("a", flags=["rebase_required"], worktree_path="/w/a", repo_root="/w/r"))

    class FlagMidway(GitWorktreeManager):
        def rebase_onto_base(self, **kw):
            store.patch("a", {"flags": ["rebase_required", "checks_failed"]})
            return "abc123"

    manager = _manager(store)
    manager.worktrees = FlagMidway()
    manager.rebase_session("a")
    saved = store.get("a")
    assert saved.flags == ["checks_failed"]
    assert saved.base_sha == "abc123"
