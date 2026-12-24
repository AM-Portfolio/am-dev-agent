"""A late finish for a stage that already passed launches nothing."""

from __future__ import annotations

from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import Evidence, Launch
from am_dev_agent.adapters.workflow.service import advance_work_item
from am_dev_agent.adapters.workflow.stages import default_specs

GOOD = Evidence(
    commits_ahead=1, changed_files=("a.py",), todo_open=(), plan_result=None,
    review_result=None, check_exit=0, check_configured=True, pr_url=None,
)


def test_late_finish_of_a_passed_stage_launches_nothing() -> None:
    store = MemoryWorkItemStore()
    engine = WorkflowEngine(default_specs())
    item = engine.new_item(repo="am-x", slug="late", branch="feat/late")
    item.stages["plan"].status = "passed"
    item.stages["implement"].status = "passed"
    item = store.put(item)
    launched: list[str] = []

    action = advance_work_item(
        item.id, "late-session", stage="implement", evidence=GOOD,
        work_store=store, engine=engine,
        launch_stage=lambda _i, a: launched.append(a.stage),
    )

    assert launched == []
    assert isinstance(action, Launch) and action.stage == "test"
    assert store.get(item.id).version == item.version
