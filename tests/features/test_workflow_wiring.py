"""Wiring tests: session start/finish -> WorkItem engine -> next launch / merge gate."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.coding.base import CodingBackendAdapter, CodingSession
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.merge.manager import MergeManager, StubPrOpener
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import Evidence, Launch, Wait
from am_dev_agent.adapters.workflow.service import advance_work_item, approve_plan
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.shared.errors import BadRequestError


class _StubAdapter(CodingBackendAdapter):
    backend_id = "claude_code"
    title = "Claude"
    kind = "cli"

    def probe(self) -> dict:
        return {"id": self.backend_id, "available": True}

    def start(self, *, task: str, requester: str, repo: str | None = None, store, session_id: str | None = None, **facts) -> CodingSession:
        now = time.time()
        return CodingSession(
            id=session_id or store.new_id(),
            backend=self.backend_id,
            task=task,
            status="queued",
            requester=requester,
            created_at=now,
            updated_at=now,
            repo=repo,
            **facts,
        )


def _registry(monkeypatch, *, dry_run: bool = True) -> tuple[CodingBackendRegistry, MemoryWorkItemStore]:
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1" if dry_run else "0")
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    work_store = MemoryWorkItemStore()
    reg = CodingBackendRegistry(
        adapters=[_StubAdapter()],
        store=MemorySessionStore(),
        work_store=work_store,
    )
    return reg, work_store


def _good_plan_ev() -> Evidence:
    return Evidence(
        commits_ahead=0,
        changed_files=(),
        todo_open=(),
        plan_result={"plan": {"todo": [{"text": "step 1", "done": False}]}},
        review_result=None,
        check_exit=None,
        check_configured=False,
        pr_url=None,
    )


def test_session_start_reuses_work_item_for_same_repo_and_slug(monkeypatch) -> None:
    reg, work_store = _registry(monkeypatch)
    s1 = reg.start_session(
        backend="claude_code",
        task="plan feature x",
        requester="alice",
        repo="am-x",
        phase="plan",
        slug="feat-x",
    )
    assert s1.work_id is not None
    reg.cancel_session(s1.id)

    s2 = reg.start_session(
        backend="claude_code",
        task="implement feature x",
        requester="alice",
        repo="am-x",
        phase="implement",
        slug="feat-x",
    )
    assert s2.work_id == s1.work_id
    assert len(work_store.list()) == 1


def test_finished_session_with_no_commits_relaunches_implement(monkeypatch) -> None:
    reg, work_store = _registry(monkeypatch)
    s1 = reg.start_session(
        backend="claude_code",
        task="plan feature y",
        requester="alice",
        repo="am-x",
        phase="plan",
        slug="feat-y",
    )
    # Pass plan first (mark s1 completed as a finished session would be)
    reg.store.patch(s1.id, {"status": "completed"})
    reg.advance_session_work(s1, _good_plan_ev())
    approve_plan(s1.work_id, by="human:alice", work_store=work_store)
    # Launch implement session
    s_impl = reg.start_session(
        backend="claude_code",
        task="implement feature y",
        requester="alice",
        repo="am-x",
        phase="implement",
        slug="feat-y",
        work_id=s1.work_id,
        approver=True,
    )
    reg.store.patch(s_impl.id, {"status": "completed"})

    no_commits_ev = Evidence(
        commits_ahead=0,
        changed_files=(),
        todo_open=(),
        plan_result=None,
        review_result=None,
        check_exit=None,
        check_configured=False,
        pr_url=None,
    )
    action = reg.advance_session_work(s_impl, no_commits_ev)
    assert isinstance(action, Launch)
    assert action.stage == "implement"
    assert any(f.code == "no_commits" for f in action.failures)

    # A relaunched session should now exist in the store with no_commits in its task
    sessions = reg.store.list(limit=20)
    relaunched = [s for s in sessions if s.id not in {s1.id, s_impl.id}]
    assert len(relaunched) == 1
    assert "no_commits" in relaunched[0].task
    assert "plan feature y" in relaunched[0].task
    assert "docs/feat-y/TODO.md" in relaunched[0].task


def test_plan_to_implement_waits_for_approval(monkeypatch) -> None:
    reg, _ = _registry(monkeypatch)
    s1 = reg.start_session(
        backend="claude_code",
        task="plan gated",
        requester="alice",
        repo="am-x",
        phase="plan",
        slug="feat-gated",
        gates={"plan": "require_approval"},
    )
    before = len(reg.store.list(limit=20))
    action = reg.advance_session_work(s1, _good_plan_ev())
    assert isinstance(action, Wait)
    assert action.stage == "implement"
    assert len(reg.store.list(limit=20)) == before


def test_duplicate_finish_launches_once() -> None:
    work_store = MemoryWorkItemStore()
    eng = WorkflowEngine(default_specs())
    new = eng.new_item(repo="am-x", slug="dup", branch="feat/dup")
    new.plan_approved_by = "human:alice"
    item = work_store.put(new)
    launched: list[str] = []

    a1 = advance_work_item(
        item.id,
        "sess-1",
        stage="plan",
        evidence=_good_plan_ev(),
        work_store=work_store,
        engine=eng,
        launch_stage=lambda _it, act: launched.append(act.stage),
    )
    a2 = advance_work_item(
        item.id,
        "sess-1",
        stage="plan",
        evidence=_good_plan_ev(),
        work_store=work_store,
        engine=eng,
        launch_stage=lambda _it, act: launched.append(act.stage),
    )
    assert isinstance(a1, Launch) and a1.stage == "implement"
    assert isinstance(a2, Launch) and a2.stage == "implement"
    assert launched == ["implement"]


def test_merge_enqueue_blocked_until_test_and_review_pass(tmp_path: Path) -> None:
    store = MemorySessionStore()
    work_store = MemoryWorkItemStore()
    eng = WorkflowEngine(default_specs())
    item = eng.new_item(repo="am-x", slug="mg", branch="feat/mg")
    item.stages["plan"].status = "passed"
    item.stages["implement"].status = "passed"
    item = work_store.put(item)

    now = time.time()
    sess = CodingSession(
        id="s-mg",
        backend="claude_code",
        task="feat mg",
        status="coding_done",
        requester="alice",
        created_at=now,
        updated_at=now,
        repo="am-x",
        branch="feat/mg",
        flags=["skip_review_gate"],  # old flag no longer bypasses when work_id is set
        work_id=item.id,
    )
    store.put(sess)

    mgr = MergeManager(
        store=store,
        tracker=ChangeTracker(),
        worktrees=GitWorktreeManager(),
        pr_opener=StubPrOpener(),
        work_store=work_store,
    )
    with pytest.raises(BadRequestError, match="test"):
        mgr.enqueue("s-mg")

    item.stages["test"].status = "passed"
    item.stages["review"].status = "skipped"
    item.stages["review"].skipped_by = "human:alice"
    item.stages["review"].skip_reason = "waived"
    work_store.put(item)

    enqueued = mgr.enqueue("s-mg")
    assert enqueued.merge_state == "awaiting_human_merge"


def test_local_exit_keeps_the_verdict_and_a_duplicate_exit_cannot_erase_it(monkeypatch) -> None:
    reg, work_store = _registry(monkeypatch)
    first = reg.start_session(
        backend="claude_code", task="plan feature v", requester="alice", repo="am-x",
        phase="plan", slug="feat-v",
    )
    first.status = "coding_done"
    reg._on_cli_exit(first)  # no plan result: the stage fails
    got = reg.store.get(first.id)
    assert got.verdict == "failed" and got.failure_codes

    (second,) = [s for s in reg.store.list() if s.id != first.id]  # the launched retry
    second.status, second.result = "coding_done", {"kind": "plan", **_good_plan_ev().plan_result}
    reg._on_cli_exit(second)
    assert work_store.get(first.work_id).stages["plan"].status == "passed"
    assert (reg.store.get(second.id).verdict, reg.store.get(second.id).failure_codes) == ("passed", [])

    reg._on_cli_exit(reg.store.get(first.id))  # late duplicate of the first run
    assert reg.store.get(first.id).verdict == "failed"
