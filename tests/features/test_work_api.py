"""HTTP API tests for /api/v1/dev-agent/work."""

from __future__ import annotations

import base64
import json

from fastapi.testclient import TestClient

from am_dev_agent.adapters.coding.base import CodingBackendAdapter, CodingSession
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import Failure
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.app import create_app


class _FakeAdapter(CodingBackendAdapter):
    backend_id = "claude_code"
    title = "Claude"
    kind = "cli"

    def probe(self) -> dict:
        return {"id": self.backend_id, "available": True}

    def start(self, *, task: str, requester: str, repo: str | None = None, store, session_id: str | None = None, **facts) -> CodingSession:
        import time

        now = time.time()
        return CodingSession(
            id=session_id or store.new_id(),
            backend=self.backend_id,
            task=task,
            status="queued",
            requester=requester,
            created_at=now,
            updated_at=now,
            repo=repo,
            **facts,
        )


def _token(sub: str, roles: list[str]) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    pay = base64.urlsafe_b64encode(
        json.dumps({"sub": sub, "roles": roles}).encode()
    ).rstrip(b"=").decode()
    return f"{hdr}.{pay}."


def _client(monkeypatch) -> tuple[TestClient, MemoryWorkItemStore]:
    import am_dev_agent.app as app_module
    from am_dev_agent.adapters.dispatch import remote_config

    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    monkeypatch.setattr(app_module, "check_remote_config", lambda: None)
    monkeypatch.setattr(remote_config, "check_remote_config", lambda: None)
    work_store = MemoryWorkItemStore()
    reg = CodingBackendRegistry(
        adapters=[_FakeAdapter()],
        store=MemorySessionStore(),
        work_store=work_store,
    )
    app = create_app(coding=reg)
    return TestClient(app), work_store


def test_api_skip_required_stage_as_agent_is_forbidden(monkeypatch) -> None:
    client, work_store = _client(monkeypatch)
    eng = WorkflowEngine(default_specs())
    item = work_store.put(eng.new_item(repo="am-x", slug="feat-a", branch="feat/a"))

    agent_hdr = {"Authorization": f"Bearer {_token('agent:planner', ['dev-agent-operator'])}"}
    resp = client.post(
        f"/api/v1/dev-agent/work/{item.id}/skip",
        json={"stage": "review", "reason": "not needed"},
        headers=agent_hdr,
    )
    assert resp.status_code == 403

    human_hdr = {"Authorization": f"Bearer {_token('alice', ['dev-agent-operator'])}"}
    resp_ok = client.post(
        f"/api/v1/dev-agent/work/{item.id}/skip",
        json={"stage": "review", "reason": "waived by lead"},
        headers=human_hdr,
    )
    assert resp_ok.status_code == 200
    assert resp_ok.json()["item"]["stages"]["review"]["status"] == "skipped"
    assert resp_ok.json()["item"]["stages"]["review"]["skippedBy"] == "human:alice"


def test_api_retrigger_resets_attempts_and_launches(monkeypatch) -> None:
    client, work_store = _client(monkeypatch)
    eng = WorkflowEngine(default_specs())
    item = eng.new_item(repo="am-x", slug="feat-b", branch="feat/b")
    item.stages["plan"].status = "blocked"
    item.stages["plan"].attempts = 2
    item.stages["plan"].failures = [Failure("no_todo", "missing todo")]
    item = work_store.put(item)

    hdr = {"Authorization": f"Bearer {_token('alice', ['dev-agent-operator'])}"}
    resp = client.post(
        f"/api/v1/dev-agent/work/{item.id}/retrigger",
        json={"stage": "plan"},
        headers=hdr,
    )
    assert resp.status_code == 200
    plan_st = resp.json()["item"]["stages"]["plan"]
    assert plan_st["status"] == "pending"
    assert plan_st["attempts"] == 0
    assert plan_st["failures"] == []

    lookup = client.get("/api/v1/dev-agent/work?repo=am-x&slug=feat-b", headers=hdr)
    assert lookup.status_code == 200
    assert lookup.json()["item"]["id"] == item.id
