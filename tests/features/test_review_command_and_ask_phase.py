"""A supplied check command needs an admin; a changed phase never opens a code run."""

from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.session_policy.policy import default_session_policy
from am_dev_agent.adapters.workflows.runner import PhaseResult
from am_dev_agent.shared.errors import BadRequestError
from tests.features.test_design_first import _item
from tests.features.test_workflow_wiring import _registry


@pytest.fixture
def world(monkeypatch):
    import am_dev_agent.app as app_module
    import am_dev_agent.features.coordination.api as coordination
    from am_dev_agent.adapters.dispatch import remote_config

    reg, work_store = _registry(monkeypatch)
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setattr(app_module, "check_remote_config", lambda: None)
    monkeypatch.setattr(remote_config, "check_remote_config", lambda: None)
    ran: list[str] = []
    monkeypatch.setattr(coordination, "run_check_command",
                        lambda cmd, cwd=None: ran.append(cmd) or PhaseResult(phase="check", ok=True))
    return TestClient(app_module.create_app(coding=reg)), reg, work_store, ran


def _hdr(role: str) -> dict[str, str]:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return {"Authorization": f'Bearer {enc({"alg": "none"})}.{enc({"sub": "u", "roles": [role]})}.'}


def _session(reg, work_id: str, phase: str, status: str = "running", docs_only: bool = False):
    s = new_remote_session(
        session_id="code-x", backend="claude_code", task="t", requester="u", repo="am-x", slug="old"
    )
    s.status, s.work_id, s.docs_only = status, work_id, docs_only
    s.session_policy = default_session_policy(phase=phase)
    reg.store.put(s)
    return s


def _review(client, role, body):
    return client.post("/api/v1/dev-agent/sessions/code-x/review-complete", headers=_hdr(role), json=body)


@pytest.mark.parametrize("role", ["jarvis-operator", "jarvis-approver", "am-ops", "dev-agent-operator"])
def test_only_an_admin_supplies_a_check_command(world, role):
    client, reg, work_store, ran = world
    _session(reg, _item(work_store, "old").id, "implement")
    assert _review(client, role, {"required_check_command": "echo hi"}).status_code == 403
    assert ran == [] and "review_complete" not in reg.store.get("code-x").flags
    assert _review(client, role, {}).status_code == 200


@pytest.mark.parametrize("role", ["jarvis-admin", "am-admin"])
def test_admin_supplies_a_check_command(world, role):
    client, reg, work_store, ran = world
    _session(reg, _item(work_store, "old").id, "implement")
    assert _review(client, role, {"required_check_command": "echo hi"}).status_code == 200
    assert ran == ["echo hi"]


@pytest.mark.parametrize("phase", ["plan", "analysis", "review"])
def test_an_ask_cannot_move_a_code_run_to_a_design_free_phase(world, phase):
    _, reg, work_store, _ = world
    _session(reg, _item(work_store, "old").id, "implement")
    asked = reg.submit_ask("code-x", question="which?", options=["a", "b"], phase=phase)
    assert asked.session_policy.phase == "implement"
    assert asked.pending_prompt is not None
    reg.store.patch("code-x", {"status": "paused", "pending_prompt": None})
    with pytest.raises(BadRequestError, match="design"):
        reg.resume_session("code-x")


def test_a_code_run_marked_reviewed_still_needs_the_design_to_resume(world):
    client, reg, work_store, _ = world
    _session(reg, _item(work_store, "old").id, "implement")
    assert _review(client, "jarvis-operator", {}).status_code == 200
    reg.store.patch("code-x", {"status": "paused"})
    with pytest.raises(BadRequestError, match="design"):
        reg.resume_session("code-x")


def test_a_docs_only_run_still_resumes_before_approval(world):
    _, reg, work_store, _ = world
    _session(reg, _item(work_store, "old").id, "plan", status="paused", docs_only=True)
    assert reg.resume_session("code-x").status == "queued"
