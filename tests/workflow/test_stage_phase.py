"""Every pipeline stage name survives the session policy; a failing PR stage stops."""

from __future__ import annotations

from dataclasses import replace

import pytest

from am_dev_agent.adapters.session_policy.policy import default_session_policy
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import Blocked, Evidence
from am_dev_agent.adapters.workflow.service import advance_work_item
from am_dev_agent.adapters.workflow.stages import STAGES, default_specs


@pytest.mark.parametrize("stage", STAGES)
def test_stage_name_is_kept(stage: str) -> None:
    assert default_session_policy(phase=stage).phase == stage


@pytest.mark.parametrize("stage", ["pr", "deploy"])
def test_new_stages_do_not_wait_for_a_person(stage: str) -> None:
    assert default_session_policy(phase=stage).gates[stage] == "auto_with_recommended"


def test_failing_pr_stage_stops_after_two_attempts() -> None:
    store = MemoryWorkItemStore()
    engine = WorkflowEngine(default_specs())
    item = engine.new_item(repo="am-x", slug="pr-loop", branch="feat/pr-loop")
    for name in ("plan", "implement", "test", "review"):
        item.stages[name].status = "passed"
    item = store.put(item)

    no_pr = Evidence(
        commits_ahead=1, changed_files=("a.py",), todo_open=(), plan_result=None,
        review_result=None, check_exit=0, check_configured=True, pr_url=None,
    )
    launched: list[str] = []
    for n in range(2):
        action = advance_work_item(
            item.id,
            f"pr-{n}",
            stage=default_session_policy(phase="pr").phase,
            evidence=replace(no_pr),
            work_store=store,
            engine=engine,
            launch_stage=lambda _i, a: launched.append(a.stage),
        )

    assert launched == ["pr"]
    assert isinstance(action, Blocked)
    assert store.get(item.id).stages["pr"].attempts == 2
