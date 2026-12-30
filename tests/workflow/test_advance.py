"""A late finish for a stage that already passed launches nothing."""

from __future__ import annotations

from dataclasses import replace

from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import Evidence, Launch
from am_dev_agent.adapters.workflow.service import advance_work_item
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.adapters.workflow.verdict import run_verdict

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


def _ready_to_implement() -> tuple[MemoryWorkItemStore, str]:
    store = MemoryWorkItemStore()
    item = WorkflowEngine(default_specs()).new_item(repo="am-x", slug="v", branch="feat/v")
    item.stages["plan"].status = "passed"
    item.plan_approved_by = "human:alice"
    return store, store.put(item).id


def _finish(store, work_id, sid, *, stage="implement", evidence=GOOD) -> None:
    advance_work_item(
        work_id, sid, stage=stage, evidence=evidence, work_store=store, auto_launch=False
    )


def test_verdict_belongs_to_the_last_run_of_a_judged_stage() -> None:
    store, work_id = _ready_to_implement()
    _finish(store, work_id, "first", evidence=replace(GOOD, commits_ahead=0))
    codes = [f.code for f in store.get(work_id).stages["implement"].failures]
    assert codes
    assert run_verdict(store.get(work_id), "implement", "first") == ("failed", codes)

    _finish(store, work_id, "second")
    item = store.get(work_id)
    assert run_verdict(item, "implement", "second") == ("passed", [])
    assert run_verdict(item, "implement", "first") == ("not_judged", [])

    _finish(store, work_id, "late")
    assert run_verdict(store.get(work_id), "implement", "late") == ("not_judged", [])


def test_a_skipped_stage_or_no_item_is_not_judged() -> None:
    store, work_id = _ready_to_implement()
    _finish(store, work_id, "impl")
    _finish(store, work_id, "tester", stage="test", evidence=replace(GOOD, check_configured=False))
    item = store.get(work_id)
    assert item.stages["test"].status == "skipped"
    assert run_verdict(item, "test", "tester") == ("not_judged", [])
    assert run_verdict(None, "test", "tester") == ("not_judged", [])
    assert run_verdict(item, "", "tester") == ("not_judged", [])
