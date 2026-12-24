"""Tests for short Zoho Cliq card, built-in review page, and double-confirmed Approve/Reject."""

from __future__ import annotations

import pytest
from am_dev_agent.adapters.coding.base import CodingBackendAdapter, CodingSession
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.notifications import build_cliq_card, sign_action_token
from am_dev_agent.app import create_app
from fastapi.testclient import TestClient


class _FakeAdapter(CodingBackendAdapter):
    backend_id = "claude-code"

    def probe(self):
        return {"backend": self.backend_id, "available": True}

    def start(self, **kwargs) -> CodingSession:
        raise NotImplementedError


def test_cliq_short_card_review_page_and_actions(monkeypatch: pytest.MonkeyPatch) -> None:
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
        task="Fix API Gateway Dockerfile build failure",
        requester="github-ci",
        repo="am-gateways",
        slug="fix-gw",
    )
    s1.status = "paused"
    s1.pause_reason = "awaiting_approval"
    s1.branch = "develop"
    s1.priority = 50
    reg.store.put(s1)

    card = build_cliq_card(
        session_id="code-cliq-1",
        title="Fix API Gateway Dockerfile build failure",
        repo="am-gateways",
        branch="develop",
        priority_label="P1",
        summary="Fix Dockerfile assertion in api-gateway.",
        review_url="https://github.com/AM-Portfolio/am-gateways/pull/34",
        public_url="https://am-dev.asrax.in",
    )
    assert card["card"]["theme"] == "modern-inline"
    assert "code-cliq-1" not in card["text"]
    assert [b["label"] for b in card["buttons"]] == ["Review & Decide"]
    assert "/api/v1/dev-agent/sessions/code-cliq-1/review?token=" in card["buttons"][0]["action"]["data"]["web"]

    # Invalid token rejected on /review
    r_bad = client.get("/api/v1/dev-agent/sessions/code-cliq-1/review?token=bad")
    assert r_bad.status_code == 401

    # Built-in review page renders summary, GitHub link, and double-confirmed Approve/Reject forms
    tok_rev = sign_action_token("code-cliq-1", "review")
    r_rev = client.get(f"/api/v1/dev-agent/sessions/code-cliq-1/review?token={tok_rev}")
    assert r_rev.status_code == 200
    assert "https://github.com/AM-Portfolio/am-gateways/tree/develop" in r_rev.text
    assert "Approve & Run" in r_rev.text
    assert "Reject" in r_rev.text
    assert "confirm(" in r_rev.text
    assert reg.store.get("code-cliq-1").status == "paused"

    # Approve via POST executes approval
    tok_app = sign_action_token("code-cliq-1", "approve")
    r_ok = client.post(
        f"/api/v1/dev-agent/sessions/code-cliq-1/action?decision=approve&token={tok_app}"
    )
    assert r_ok.status_code == 200
    assert "Approved" in r_ok.text
    assert reg.store.get("code-cliq-1").status == "running"

    # Second click on Approve is idempotent (200 Already Approved, never 500)
    r_ok2 = client.post(
        f"/api/v1/dev-agent/sessions/code-cliq-1/action?decision=approve&token={tok_app}"
    )
    assert r_ok2.status_code == 200
    assert "Already Approved" in r_ok2.text

    # Reject via POST cancels session
    tok_rej = sign_action_token("code-cliq-1", "reject")
    r_rej = client.post(
        f"/api/v1/dev-agent/sessions/code-cliq-1/action?decision=reject&token={tok_rej}"
    )
    assert r_rej.status_code == 200
    assert "Rejected" in r_rej.text
    assert reg.store.get("code-cliq-1").status == "cancelled"
