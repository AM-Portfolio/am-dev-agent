"""A person approves a design from the API or Cliq; agents cannot through MCP."""

from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow.model import Evidence
from tests.features.test_workflow_wiring import _StubAdapter

PLAN_DONE = Evidence(
    commits_ahead=1, changed_files=("docs/gate/PLAN.md",), todo_open=(),
    plan_result={"plan": {"todo": [{"text": "t", "done": False}]}},
    review_result=None, check_exit=None, check_configured=False, pr_url=None,
)


def _auth(user: str) -> dict[str, str]:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    token = f'{enc({"alg": "none"})}.{enc({"sub": user, "roles": ["dev-agent-operator"]})}.'
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def world(monkeypatch):
    import am_dev_agent.adapters.notifications as notifications
    import am_dev_agent.app as app_module
    from am_dev_agent.adapters.dispatch import remote_config

    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    monkeypatch.setenv("DEV_AGENT_WEBHOOK_SECRET", "test-secret-123")
    monkeypatch.setattr(app_module, "check_remote_config", lambda: None)
    monkeypatch.setattr(remote_config, "check_remote_config", lambda: None)
    notified: list[dict] = []
    monkeypatch.setattr(notifications, "notify_approval_needed", lambda **kw: notified.append(kw))
    reg = CodingBackendRegistry(
        adapters=[_StubAdapter()], store=MemorySessionStore(), work_store=MemoryWorkItemStore()
    )
    plan = reg.start_session(
        backend="claude_code", task="add it", requester="u", repo="am-x", phase="plan", slug="gate"
    )
    reg.store.patch(plan.id, {"status": "completed"})
    reg.advance_session_work(plan, PLAN_DONE)
    client = TestClient(app_module.create_app(coding=reg))
    return client, reg, plan, notified


def _phases(reg) -> list[str]:
    return sorted(s.session_policy.phase for s in reg.store.list(limit=20))


def test_waiting_design_notifies_once(world):
    _, reg, plan, notified = world
    reg.advance_session_work(plan, PLAN_DONE)  # the same finish delivered twice
    assert len(notified) == 1
    assert notified[0]["session_id"] == plan.id
    assert "design" in notified[0]["title"].lower()


def test_approve_endpoint_launches_implement_once(world):
    client, reg, plan, _ = world
    first = client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve", headers=_auth("alice"))
    assert first.status_code == 200, first.text
    assert _phases(reg) == ["implement", "plan"]
    assert reg.work_store.get(plan.work_id).plan_approved_by == "human:alice"
    client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve", headers=_auth("alice"))
    assert _phases(reg) == ["implement", "plan"]


def test_cliq_approve_launches_implement(world):
    from am_dev_agent.adapters.notifications import sign_action_token

    client, reg, plan, _ = world
    token = sign_action_token(plan.id, "approve")
    r = client.post(f"/api/v1/dev-agent/sessions/{plan.id}/action?decision=approve&token={token}")
    assert r.status_code == 200, r.text
    assert _phases(reg) == ["implement", "plan"]
    assert reg.work_store.get(plan.work_id).plan_approved_by == "human:cliq"


def test_mcp_cannot_approve_a_design(world, monkeypatch):
    from types import SimpleNamespace

    from am_dev_agent.mcp import tools

    _, reg, plan, _ = world
    monkeypatch.setattr(tools, "get_deps", lambda: SimpleNamespace(coding=reg))
    out = tools.dev_agent_approve_session(plan.id)
    assert out["ok"] is False and "design approval" in out["error"]
    assert _phases(reg) == ["plan"]
    assert reg.work_store.get(plan.work_id).plan_approved_by is None
