"""No implement stage launches until a human approves the plan."""

from __future__ import annotations

import pytest

from am_dev_agent.adapters.work_store.codec import work_item_from_dict, work_item_to_dict
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow import service
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import Failure, Launch, Wait
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.shared.errors import BadRequestError

WAITING = Wait("implement", "awaiting_approval")


@pytest.fixture
def engine() -> WorkflowEngine:
    return WorkflowEngine(default_specs())


@pytest.fixture
def planned_item(engine):
    item = engine.new_item(repo="am-x", slug="gate", branch="feat/gate")
    item.stages["plan"].status = "passed"
    return item


@pytest.fixture
def store(planned_item):
    s = MemoryWorkItemStore()
    s.put(planned_item)
    return s


def test_implement_waits_for_approval(engine, planned_item):
    assert engine.next_action(planned_item) == WAITING


def test_failed_unapproved_implement_still_waits(engine, planned_item):
    planned_item.stages["implement"].status = "failed"
    planned_item.stages["implement"].failures = [Failure("x", "y")]
    assert engine.next_action(planned_item) == WAITING


def test_skipped_plan_needs_no_approval(engine, planned_item):
    planned_item.stages["plan"].status = "skipped"
    assert engine.next_action(planned_item) == Launch("implement")


@pytest.mark.parametrize("by", ["claude-code", "agent:x", "", "human:"])
def test_only_a_human_can_approve(engine, planned_item, by):
    with pytest.raises(BadRequestError):
        engine.approve_plan(planned_item, by=by)


def test_cannot_approve_before_the_plan_passed(engine):
    item = engine.new_item(repo="am-x", slug="early", branch="feat/early")
    with pytest.raises(BadRequestError):
        engine.approve_plan(item, by="human:owner")


def test_second_approval_is_refused_and_launches_once(engine, planned_item, store):
    launched: list[str] = []
    kw = {"by": "human:owner", "work_store": store,
          "launch_stage": lambda _i, a: launched.append(a.stage)}
    saved = service.approve_plan(planned_item.id, **kw)
    with pytest.raises(BadRequestError):
        service.approve_plan(planned_item.id, **kw)
    assert saved.plan_approved_by == "human:owner"
    assert launched == ["implement"]


def test_retriggered_plan_needs_a_new_approval(planned_item, store):
    item = store.get(planned_item.id)
    item.plan_approved_by = "human:owner"
    item.stages["plan"].status = "failed"
    store.put(item)
    service.retrigger_stage(planned_item.id, "plan", work_store=store)
    assert store.get(planned_item.id).plan_approved_by is None


def test_retriggering_a_later_stage_keeps_the_approval(planned_item, store):
    item = store.get(planned_item.id)
    item.plan_approved_by = "human:owner"
    item.stages["implement"].status = "failed"
    store.put(item)
    service.retrigger_stage(planned_item.id, "implement", work_store=store)
    assert store.get(planned_item.id).plan_approved_by == "human:owner"


def test_approval_survives_storage(planned_item):
    planned_item.plan_approved_by = "human:owner"
    again = work_item_from_dict(work_item_to_dict(planned_item))
    assert again.plan_approved_by == "human:owner"


def test_item_stored_without_the_field_still_waits(engine, planned_item):
    data = work_item_to_dict(planned_item)
    data.pop("plan_approved_by")
    assert engine.next_action(work_item_from_dict(data)) == WAITING


def test_approval_is_dated_without_touching_the_input(planned_item):
    engine = WorkflowEngine(default_specs(), now=lambda: 500.0)
    out = engine.approve_plan(planned_item, by="human:owner")
    assert out.approvals == [{"by": "human:owner", "at": 500.0, "withdrawn_at": None}]
    assert planned_item.approvals == []


def test_retriggered_plan_withdraws_the_approval(engine, planned_item, store):
    store.put(engine.approve_plan(store.get(planned_item.id), by="human:owner"))
    item = store.get(planned_item.id)
    item.stages["plan"].status = "failed"
    store.put(item)
    service.retrigger_stage(planned_item.id, "plan", work_store=store)
    [entry] = store.get(planned_item.id).approvals
    assert entry["by"] == "human:owner"
    assert entry["withdrawn_at"] is not None


def test_retriggering_a_later_stage_keeps_the_approval_open(engine, planned_item, store):
    store.put(engine.approve_plan(store.get(planned_item.id), by="human:owner"))
    item = store.get(planned_item.id)
    item.stages["implement"].status = "failed"
    store.put(item)
    service.retrigger_stage(planned_item.id, "implement", work_store=store)
    [entry] = store.get(planned_item.id).approvals
    assert entry["withdrawn_at"] is None


def test_failed_implement_launch_withdraws_the_approval(planned_item, store):
    def boom(_item, _action):
        raise RuntimeError("no worker")

    kw = {"by": "human:owner", "work_store": store}
    with pytest.raises(RuntimeError):
        service.approve_plan(planned_item.id, launch_stage=boom, **kw)
    saved = store.get(planned_item.id)
    assert saved.plan_approved_by is None
    [first] = saved.approvals
    assert first["withdrawn_at"] is not None
    again = service.approve_plan(planned_item.id, **kw).approvals
    assert again[0] == first and again[1]["withdrawn_at"] is None
