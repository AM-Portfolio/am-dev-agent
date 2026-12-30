"""One approval covers the approved task, not later work a caller names on the same item."""

from __future__ import annotations

import base64
import json

import pytest

from am_dev_agent.shared.errors import BadRequestError
from tests.features.test_design_first import _item
from tests.features.test_plan_approval_api import _auth, world  # noqa: F401
from tests.features.test_workflow_wiring import _registry


@pytest.fixture
def coding(monkeypatch):
    return _registry(monkeypatch)


@pytest.fixture
def approved(world):  # noqa: F811
    """`add it` planned and approved; the implement run it launched has failed."""
    client, reg, plan, _ = world
    r = client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve", headers=_auth("alice"))
    assert r.status_code == 200, r.text
    for s in reg.store.list(limit=20):
        reg.store.patch(s.id, {"status": "failed" if s.session_policy.phase == "implement" else "completed"})
    return client, reg, plan


def _start(reg, task="add something else", **kw):
    return reg.start_session(
        backend="claude_code", task=task, requester="u", repo="am-x", slug="gate", **kw
    )


def _header(roles: list[str], user: str = "bob") -> dict[str, str]:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return {"Authorization": f"Bearer {enc({'alg': 'none'})}.{enc({'sub': user, 'roles': roles})}."}


def _post(client, headers, task="add something else", **body):
    return client.post("/api/v1/dev-agent/sessions", headers=headers, json={
        "backend": "claude_code", "task": task, "repo": "am-x", "slug": "gate",
        "phase": "implement", **body})


@pytest.mark.parametrize("phase", [None, "implement", "test", "pr", "deploy"])
def test_another_task_on_approved_work_is_refused(approved, phase):
    _, reg, _ = approved
    before = len(reg.store.list(limit=20))
    with pytest.raises(BadRequestError, match="approver"):
        _start(reg, phase=phase)
    assert len(reg.store.list(limit=20)) == before


def test_an_approver_may_run_another_task(approved):
    _, reg, _ = approved
    s = _start(reg, phase="implement", approver=True)
    assert s.session_policy.phase == "implement" and not s.docs_only


@pytest.mark.parametrize("phase", ["analysis", "review"])
def test_another_task_may_still_be_read_but_only_writes_docs(approved, phase):
    _, reg, _ = approved
    assert _start(reg, phase=phase).docs_only
    reg.cancel_session(next(s.id for s in reg.store.list(limit=20) if s.status == "queued"))
    assert not _start(reg, phase=phase, approver=True).docs_only


def test_the_approved_task_may_be_retried(approved):
    _, reg, _ = approved
    s = _start(reg, task="  add it ", phase="implement")
    assert s.session_policy.phase == "implement" and not s.docs_only


def test_the_approved_task_is_not_retried_once_implemented(approved):
    _, reg, plan = approved
    item = reg.work_store.get(plan.work_id)
    item.stages["implement"].status = "passed"
    reg.work_store.put(item)
    with pytest.raises(BadRequestError, match="approver"):
        _start(reg, task="add it", phase="implement")


def test_an_engine_launched_stage_needs_nobody(approved):
    _, reg, plan = approved
    s = reg.launch_work_stage(reg.work_store.get(plan.work_id), "implement", requester="u")
    assert s.session_policy.phase == "implement" and not s.docs_only


def test_work_with_a_skipped_plan_has_no_task_to_retry(coding):
    reg, work_store = coding
    _item(work_store, "gate", plan="skipped")
    with pytest.raises(BadRequestError, match="approver"):
        _start(reg, phase="implement")


@pytest.mark.parametrize("roles,status", [
    (["jarvis-operator"], 400),
    (["jarvis-operator", "jarvis-approver"], 200),
    (["jarvis-admin"], 200),
])
def test_the_api_takes_the_approver_role_from_the_token(approved, roles, status):
    client, _, _ = approved
    r = _post(client, _header(roles))
    assert r.status_code == status, r.text


def test_a_service_account_with_the_role_is_not_an_approver(approved):
    client, _, _ = approved
    r = _post(client, _header(["jarvis-admin"], user="service-account-hub"))
    assert r.status_code == 400, r.text


def test_repeating_a_request_with_the_same_key_returns_the_same_run(approved):
    client, reg, _ = approved
    headers = {**_header(["jarvis-admin"]), "Idempotency-Key": "k1"}
    first = _post(client, headers)
    again = _post(client, {**_header(["jarvis-operator"]), "Idempotency-Key": "k1"})
    assert again.status_code == 200 and again.json()["sessionId"] == first.json()["sessionId"]
    assert again.json()["reused"] is True
