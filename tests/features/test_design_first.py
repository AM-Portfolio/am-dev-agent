"""A new request cannot start writing code: it starts as a plan."""

from __future__ import annotations

import pytest

from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.shared.errors import BadRequestError
from tests.features.test_workflow_wiring import _registry


@pytest.fixture
def coding(monkeypatch):
    return _registry(monkeypatch)


def _start(reg, task="add an endpoint", **kw):
    return reg.start_session(
        backend="claude_code", task=task, requester="u", repo="am-x", **kw
    )


def _item(work_store, slug: str, *, plan: str = "passed", approved: str | None = None):
    item = WorkflowEngine(default_specs()).new_item(repo="am-x", slug=slug, branch="feat/" + slug)
    item.stages["plan"].status = plan
    item.plan_approved_by = approved
    return work_store.put(item)


@pytest.mark.parametrize("phase", [None, "implement", "write", "build", "test"])
def test_new_code_request_starts_as_plan(coding, phase):
    reg, _ = coding
    s = _start(reg, phase=phase, slug="ep")
    assert s.session_policy.phase == "plan"
    assert "docs/ep/PLAN.md" in s.task
    assert s.task.startswith("add an endpoint")
    assert any("no approved design" in line for line in s.logs)


@pytest.mark.parametrize("phase", ["plan", "analysis", "review"])
def test_read_and_plan_requests_are_unchanged(coding, phase):
    reg, _ = coding
    s = _start(reg, phase=phase)
    assert s.session_policy.phase == phase
    assert s.task == "add an endpoint"


def test_approved_work_runs_implement(coding):
    reg, work_store = coding
    item = _item(work_store, "ok", approved="human:owner")
    s = _start(reg, phase="implement", work_id=item.id, slug="ok", approver=True)
    assert s.session_policy.phase == "implement"


def test_skipped_plan_runs_implement(coding):
    reg, work_store = coding
    _item(work_store, "skipped", plan="skipped")
    s = _start(reg, phase="implement", slug="skipped", approver=True)
    assert s.session_policy.phase == "implement"


def test_implement_is_refused_while_the_design_waits(coding):
    reg, work_store = coding
    _item(work_store, "waiting")
    with pytest.raises(BadRequestError, match="waiting for approval"):
        _start(reg, phase="implement", slug="waiting")
    assert reg.store.list(limit=5) == []


def test_request_without_a_repo_is_unchanged(coding):
    reg, _ = coding
    s = reg.start_session(backend="claude_code", task="add a thing", requester="u", phase="implement")
    assert s.session_policy.phase == "implement"


def test_local_execution_gets_the_same_rule(coding, monkeypatch):
    reg, _ = coding
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "local")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setattr(reg.worktrees, "create", lambda **_kw: None)
    assert _start(reg, phase="implement", slug="loc").session_policy.phase == "plan"
