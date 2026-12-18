"""Tests for Zoho Cliq card notifications and signed one-click Approve/Reject."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.coding.base import CodingBackendAdapter, CodingSession
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.notifications import build_cliq_card, sign_action_token
from am_dev_agent.app import create_app


class _FakeAdapter(CodingBackendAdapter):
    backend_id = "claude-code"

    def probe(self):
        return {"backend": self.backend_id, "available": True}

    def start(self, **kwargs) -> CodingSession:
        raise NotImplementedError


def test_cliq_card_and_signed_approve_reject(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "inprocess")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_WEBHOOK_SECRET", "test-secret-123")
    monkeypatch.setenv("DEV_AGENT_ENABLED_BACKENDS", "claude-code")

    reg = CodingBackendRegistry(adapters=[_FakeAdapter()])
    app = create_app(coding=reg)
    client = TestClient(app)

    s1 = new_remote_session(
        session_id="code-cliq-1",
        backend="claude-code",
        task="fix gateway",
        requester="github-ci",
        repo="am-gateways",
        slug="fix-gw",
    )
    s1.status = "paused"
    s1.pause_reason = "awaiting_approval"
    reg.store.put(s1)

    card = build_cliq_card(
        session_id="code-cliq-1",
        work_id="work-1",
        repo="am-gateways",
        branch="fix/fix-gw",
        priority_label="P1",
        summary="Fix Dockerfile assertion",
        review_url="https://github.com/AM-Portfolio/am-gateways/pull/34",
        public_url="https://am-dev.asrax.in",
    )
    assert card["card"]["theme"] == "modern-inline"
    labels = [b["label"] for b in card["buttons"]]
    assert labels == ["Review Plan", "Approve", "Reject"]
    assert card["buttons"][0]["action"]["data"]["web"].endswith("/pull/34")

    # Invalid token rejected with 401
    r_bad = client.get("/api/v1/dev-agent/sessions/code-cliq-1/action?decision=approve&token=bad")
    assert r_bad.status_code == 401

    # Valid approve token resumes/queues session
    tok_app = sign_action_token("code-cliq-1", "approve")
    r_ok = client.get(f"/api/v1/dev-agent/sessions/code-cliq-1/action?decision=approve&token={tok_app}")
    assert r_ok.status_code == 200
    assert "Approved" in r_ok.text
    assert reg.store.get("code-cliq-1").status == "running"

    # Valid reject token cancels session
    tok_rej = sign_action_token("code-cliq-1", "reject")
    r_rej = client.get(f"/api/v1/dev-agent/sessions/code-cliq-1/action?decision=reject&token={tok_rej}")
    assert r_rej.status_code == 200
    assert "Rejected" in r_rej.text
    assert reg.store.get("code-cliq-1").status == "cancelled"
