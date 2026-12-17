"""Two accepts racing on one Idempotency-Key resolve to one session; the loser is cancelled."""

from __future__ import annotations

import threading

import pytest

from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.intake.idempotency import IdempotencyStore
from am_dev_agent.adapters.intake.models import WorkRequest
from am_dev_agent.adapters.intake.service import WorkIntake
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.temporal.coordinator import InProcessCoordinator


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_OPENHANDS_LOCAL", "1")


class LateWinner:
    """get() misses (the race window), then another request's id wins put_if_absent."""

    def __init__(self, winner: str) -> None:
        self.winner = winner

    def get(self, key: str) -> str | None:
        return None

    def put_if_absent(self, key: str, session_id: str) -> str:
        return self.winner


def _coding(tmp_path):
    return CodingBackendRegistry(
        store=MemorySessionStore(),
        lease=MemoryRepoLease(),
        worktrees=GitWorktreeManager(root=tmp_path, enabled=False),
        tracker=ChangeTracker(),
        temporal=InProcessCoordinator(),
        spawn_queue=GlobalSpawnQueue(max_parallel=8, max_depth=100),
    )


def _req(key: str) -> WorkRequest:
    return WorkRequest(source="api", backend="openhands", task="t", requester="t", idempotency_key=key)


def test_loser_of_idempotency_race_is_cancelled_and_winner_returned(tmp_path):
    coding = _coding(tmp_path)
    first = WorkIntake(coding=coding, idempotency=IdempotencyStore(path=tmp_path / "i.json"))
    winner = first.accept(_req("k1"))
    racer = WorkIntake(coding=coding, idempotency=LateWinner(winner.session_id))
    result = racer.accept(_req("k1"))
    assert result.session_id == winner.session_id and result.reused is True
    others = [s for s in coding.list_sessions() if s.id != winner.session_id]
    assert len(others) == 1 and others[0].status == "cancelled"
    assert coding.get_session(winner.session_id).status != "cancelled"


def test_same_key_twice_reuses_session(tmp_path):
    intake = WorkIntake(coding=_coding(tmp_path), idempotency=IdempotencyStore(path=tmp_path / "i.json"))
    a = intake.accept(_req("k2"))
    b = intake.accept(_req("k2"))
    assert b.session_id == a.session_id and b.reused is True


def test_stale_mapping_is_replaced_and_then_reused(tmp_path):
    idem = IdempotencyStore(path=tmp_path / "i.json")
    idem.put_if_absent("k3", "code-gone")  # survived a restart; the session did not
    intake = WorkIntake(coding=_coding(tmp_path), idempotency=idem)
    first = intake.accept(_req("k3"))
    assert first.reused is False and idem.get("k3") == first.session_id
    again = intake.accept(_req("k3"))
    assert again.session_id == first.session_id and again.reused is True


def test_concurrent_accepts_over_stale_mapping_have_one_winner(tmp_path):
    for r in range(5):
        key = f"k-stale-{r}"
        idem = IdempotencyStore(path=tmp_path / f"i{r}.json")
        idem.put_if_absent(key, "code-gone")
        coding = _coding(tmp_path)
        intake = WorkIntake(coding=coding, idempotency=idem)
        a, b = _together(lambda: intake.accept(_req(key)), lambda: intake.accept(_req(key)))
        assert a.session_id == b.session_id == idem.get(key), r
        live = [s for s in coding.list_sessions() if s.status != "cancelled"]
        assert [s.id for s in live] == [a.session_id], r


def _together(*fns):
    barrier = threading.Barrier(len(fns), timeout=10)
    out: list = [None] * len(fns)
    errors: list = []

    def run(i, fn):
        try:
            barrier.wait()
            out[i] = fn()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i, f)) for i, f in enumerate(fns)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(30)
    if errors:
        raise errors[0]
    return out
