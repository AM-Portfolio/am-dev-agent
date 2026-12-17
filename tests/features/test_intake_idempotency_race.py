"""Two accepts racing on one Idempotency-Key resolve to one session; the loser is cancelled."""

from __future__ import annotations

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
