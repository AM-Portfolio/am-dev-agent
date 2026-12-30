"""One call says where a work item is, what is done and what is left."""

from __future__ import annotations

import pytest

from am_dev_agent.adapters.workflow.progress import build_progress
from tests.features.test_plan_approval_api import _auth, world  # noqa: F401

TODO = [{"text": "t", "done": False}]


def _progress(client, plan):
    r = client.get(f"/api/v1/dev-agent/work/{plan.work_id}/progress", headers=_auth("alice"))
    assert r.status_code == 200, r.text
    return r.json()


def _approve(client, plan):
    client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve", headers=_auth("alice"))


def _implement(reg, plan):
    return next(s for s in reg.store.list(limit=20) if s.id != plan.id)


def test_waiting_for_approval(world):  # noqa: F811
    client, reg, plan, _ = world
    reg.store.patch(plan.id, {"result": {"kind": "plan", "plan": {"todo": TODO}}})
    body = _progress(client, plan)
    assert (body["currentStage"], body["state"]) == ("implement", "waiting_approval")
    assert body["completed"] == ["plan"]
    assert body["tasks"] == TODO
    assert body["stages"][0]["name"] == "plan" and body["stages"][0]["sessionIds"] == [plan.id]


@pytest.mark.parametrize("status, state", [
    ("queued", "running"), ("running", "running"), ("waiting_for_user", "running"),
    ("failed", "stalled"), ("cancelled", "stalled"), ("paused", "stalled"),
])
def test_a_session_still_working_shows_before_the_work_item_records_it(world, status, state):  # noqa: F811
    client, reg, plan, _ = world
    _approve(client, plan)
    implement = _implement(reg, plan)
    reg.store.patch(implement.id, {"status": status})
    body = _progress(client, plan)
    assert (body["currentStage"], body["state"]) == ("implement", state)
    assert body["stages"][1]["sessionIds"] == [implement.id]


def test_changed_files_are_listed_per_stage(world):  # noqa: F811
    client, reg, plan, _ = world
    reg.store.patch(plan.id, {"changed_files": ["docs/gate/PLAN.md"]})
    assert _progress(client, plan)["stages"][0]["changedFiles"] == ["docs/gate/PLAN.md"]


def test_done_has_no_current_stage(world):  # noqa: F811
    _, reg, plan, _ = world
    item = reg.work_store.get(plan.work_id)
    for stage in item.stages.values():
        stage.status = "passed"
    body = build_progress(item, {}, reg.workflow_engine)
    assert (body["state"], body["currentStage"]) == ("done", None)


def test_blocked_says_why(world):  # noqa: F811
    _, reg, plan, _ = world
    item = reg.work_store.get(plan.work_id)
    item.stages["plan"].status = "blocked"
    body = build_progress(item, {}, reg.workflow_engine)
    assert body["state"] == "blocked" and "plan" in body["blockedReason"]


def test_missing_session_is_skipped(world):  # noqa: F811
    _, reg, plan, _ = world
    body = build_progress(reg.work_store.get(plan.work_id), {}, reg.workflow_engine)
    assert body["tasks"] == [] and body["stages"][0]["changedFiles"] == []


def test_unknown_work_is_404(world):  # noqa: F811
    client = world[0]
    r = client.get("/api/v1/dev-agent/work/nope/progress", headers=_auth("alice"))
    assert r.status_code == 404
