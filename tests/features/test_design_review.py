"""Read the design and send it back with changes."""

from __future__ import annotations

import os

import pytest

from am_dev_agent.adapters.workflow.evidence import read_design
from tests.features.test_plan_approval_api import _auth, _phases, world  # noqa: F401

DESIGN = "# Gate\n\n## Approach\nUse REST."


def _url(plan, tail: str = "") -> str:
    return f"/api/v1/dev-agent/work/{plan.work_id}/design{tail}"


def _changes(client, plan, feedback="use REST", user="alice"):
    return client.post(_url(plan, "/changes"), json={"feedback": feedback}, headers=_auth(user))


def test_design_text_is_returned(world):  # noqa: F811
    client, reg, plan, _ = world
    reg.store.patch(plan.id, {"result": {"kind": "plan", "design": DESIGN,
                                         "plan": {"todo": [{"text": "t", "done": False}]}}})
    body = client.get(_url(plan), headers=_auth("alice")).json()
    assert body == {"design": DESIGN, "tasks": [{"text": "t", "done": False}], "approvedBy": None}


def test_changes_rerun_the_plan_with_feedback(world):  # noqa: F811
    client, reg, plan, _ = world
    r = _changes(client, plan)
    assert r.status_code == 200, r.text
    assert _phases(reg) == ["plan", "plan"]
    rerun = next(s for s in reg.store.list(limit=20) if s.id != plan.id)
    assert "use REST" in rerun.task and "asked for changes" in rerun.task
    assert reg.work_store.get(plan.work_id).stages["plan"].status == "pending"


def test_agent_cannot_ask_for_changes(world):  # noqa: F811
    client, reg, plan, _ = world
    assert _changes(client, plan, user="agent:x").status_code == 403
    assert _phases(reg) == ["plan"]


def test_changes_after_approval_are_refused(world):  # noqa: F811
    client, reg, plan, _ = world
    client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve", headers=_auth("alice"))
    assert _changes(client, plan).status_code == 400


def test_read_design_returns_the_plan_file_cut_to_the_limit(tmp_path):
    doc = tmp_path / "docs" / "s"
    doc.mkdir(parents=True)
    (doc / "PLAN.md").write_text("x" * 100, encoding="utf-8")
    assert read_design(tmp_path, "s", limit=10) == "x" * 10
    assert read_design(tmp_path, "missing") == ""


def test_read_design_will_not_follow_a_path_out_of_the_worktree(tmp_path):
    (tmp_path / "outside.txt").write_text("secret", encoding="utf-8")
    doc = tmp_path / "wt" / "docs" / "s"
    doc.mkdir(parents=True)
    try:
        os.symlink(tmp_path / "outside.txt", doc / "PLAN.md")
    except OSError:
        pytest.skip("symlinks not permitted here")
    assert read_design(tmp_path / "wt", "s") == ""


def test_read_design_refuses_a_slug_that_escapes(tmp_path):
    (tmp_path / "PLAN.md").write_text("secret", encoding="utf-8")
    (tmp_path / "wt" / "docs").mkdir(parents=True)
    assert read_design(tmp_path / "wt", "../..") == ""


def test_finished_plan_session_keeps_its_design(world, tmp_path):  # noqa: F811
    _, reg, plan, _ = world
    doc = tmp_path / "docs" / "gate"
    doc.mkdir(parents=True)
    (doc / "PLAN.md").write_text(DESIGN, encoding="utf-8")
    session = reg.store.get(plan.id)
    session.worktree_path, session.slug = str(tmp_path), "gate"
    session.result = {"kind": "plan"}
    reg._attach_design(session)
    assert session.result["design"] == DESIGN
