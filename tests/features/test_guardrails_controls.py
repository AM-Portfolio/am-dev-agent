"""Tests for token-cost & safety guardrails (priority filter, daily feature cap, quiet intervals, controls API)."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.coding.base import CodingBackendAdapter, CodingSession
from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.guardrails.models import GuardrailConfig
from am_dev_agent.adapters.guardrails.service import GuardrailService, active_blocked_interval
from am_dev_agent.adapters.guardrails.store import MemoryGuardrailStore
from am_dev_agent.app import create_app
from am_dev_agent.features.coordination.dispatch_loop import run_once
from am_dev_agent.mcp.tools import dev_agent_get_controls, dev_agent_update_controls


class _FakeAdapter(CodingBackendAdapter):
    backend_id = "claude-code"

    def probe(self):
        return {"backend": self.backend_id, "available": True}

    def start(self, session_id: str | None = None, **kwargs) -> CodingSession:
        return new_remote_session(
            session_id=session_id or kwargs["session_id"],
            backend=self.backend_id,
            task=kwargs["task"],
            requester=kwargs["requester"],
            repo=kwargs.get("repo"),
            slug=kwargs.get("slug"),
        )


def _auth_hdr() -> dict[str, str]:
    hdr = base64.urlsafe_b64encode(b'{"alg":"none"}').rstrip(b"=").decode()
    pay = (
        base64.urlsafe_b64encode(
            json.dumps({"sub": "alice", "roles": ["dev-agent-operator"]}).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    return {"Authorization": f"Bearer {hdr}.{pay}."}


def _client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "inprocess")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_ENABLED_BACKENDS", "claude-code")
    monkeypatch.delenv("DEV_AGENT_MAX_DAILY_FEATURES", raising=False)
    monkeypatch.delenv("DEV_AGENT_MIN_PRIORITY", raising=False)
    monkeypatch.delenv("DEV_AGENT_BLOCKED_INTERVALS", raising=False)
    monkeypatch.delenv("DEV_AGENT_PAUSED", raising=False)
    reg = CodingBackendRegistry(adapters=[_FakeAdapter()])
    from types import SimpleNamespace
    reg.worktrees.create = lambda **kw: SimpleNamespace(  # type: ignore[method-assign]
        worktree_path=f"/tmp/wt-{kw.get('session_id', 'x')}",
        branch=kw.get("branch") or "feature/auth-sso",
        slug=kw.get("slug") or "auth-sso",
        base_branch="main",
        base_sha="deadbeef",
        repo_root=".",
        reused=False,
    )
    app = create_app(coding=reg)
    return TestClient(app)


def test_controls_defaults_and_priority_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(monkeypatch)
    h = _auth_hdr()
    r = client.get("/api/v1/dev-agent/controls", headers=h)
    assert r.status_code == 200
    data = r.json()
    assert data["config"]["maxDailyFeatures"] == 10
    assert data["config"]["minPriority"] == 50
    assert data["config"]["paused"] is False
    assert data["usage"]["featuresUsedToday"] == 0
    assert data["usage"]["remainingToday"] == 10
    assert data["status"]["allowedNow"] is True

    # Explicit P2 (priority=0) is blocked by default minPriority=50
    r_p2 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "low prio", "priority": 0},
    )
    assert r_p2.status_code == 429

    # P1 (priority=50) is allowed
    r_p1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "high prio", "priority": 50, "slug": "feat-p1"},
    )
    assert r_p1.status_code == 200

    # Tighten to P0-only (minPriority=100) via controls API
    r_upd = client.put("/api/v1/dev-agent/controls", headers=h, json={"minPriority": 100})
    assert r_upd.status_code == 200
    assert r_upd.json()["config"]["minPriority"] == 100

    r_p1_blocked = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "p1 now blocked", "priority": 50, "slug": "feat-p1b"},
    )
    assert r_p1_blocked.status_code == 429

    r_p0 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "p0 allowed", "priority": 100, "slug": "feat-p0"},
    )
    assert r_p0.status_code == 200


def test_daily_feature_cap_counts_multi_repo_and_stages_as_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(monkeypatch)
    h = _auth_hdr()
    r_upd = client.patch("/api/v1/dev-agent/controls", headers=h, json={"maxDailyFeatures": 2})
    assert r_upd.status_code == 200

    # Feature 1 across multiple repos and phases (plan -> implement -> review) = ONLY 1 feature
    for phase, repo in [("plan", "repo-a"), ("implement", "repo-b"), ("review", "repo-c")]:
        resp = client.post(
            "/api/v1/dev-agent/sessions",
            headers=h,
            json={
                "backend": "claude-code",
                "task": f"{phase} auth sso",
                "repo": repo,
                "phase": phase,
                "slug": "auth-sso",
                "priority": 100,
            },
        )
        assert resp.status_code == 200

    st = client.get("/api/v1/dev-agent/controls", headers=h).json()
    assert st["usage"]["featuresUsedToday"] == 1
    assert st["usage"]["remainingToday"] == 1
    assert st["usage"]["countedFeatures"] == {"feature:auth-sso": 3}

    # Feature 2 allowed
    r2 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "fix payments", "slug": "fix-pay", "priority": 100},
    )
    assert r2.status_code == 200

    # Feature 3 blocked at daily cap (2/2)
    r3 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "third feature", "slug": "feat-3", "priority": 100},
    )
    assert r3.status_code == 429

    # Reset daily counter restores quota
    r_reset = client.post("/api/v1/dev-agent/controls/reset-daily", headers=h)
    assert r_reset.status_code == 200
    assert r_reset.json()["usage"]["featuresUsedToday"] == 0
    r3_retry = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "third feature", "slug": "feat-3", "priority": 100},
    )
    assert r3_retry.status_code == 200


def test_pause_resume_blocked_intervals_and_mcp_controls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(monkeypatch)
    h = _auth_hdr()

    # Overnight quiet interval unit check (UTC 23:00-07:00)
    cfg = GuardrailConfig(timezone="UTC", blocked_intervals=[{"start": "23:00", "end": "07:00"}])
    assert active_blocked_interval(cfg, datetime(2026, 12, 18, 23, 30, tzinfo=timezone.utc)) is not None
    assert active_blocked_interval(cfg, datetime(2026, 12, 19, 3, 15, tzinfo=timezone.utc)) is not None
    assert active_blocked_interval(cfg, datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)) is None

    # Full-day blackout blocks session creation via API
    r_iv = client.put(
        "/api/v1/dev-agent/controls",
        headers=h,
        json={"timezone": "UTC", "blockedIntervals": ["00:00-00:00"]},
    )
    assert r_iv.status_code == 200
    assert r_iv.json()["status"]["allowedNow"] is False
    r_blk = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "during blackout", "priority": 100},
    )
    assert r_blk.status_code == 429

    # Clear interval, then test emergency pause / resume
    client.put("/api/v1/dev-agent/controls", headers=h, json={"blockedIntervals": []})
    r_pause = client.post(
        "/api/v1/dev-agent/controls/pause", headers=h, json={"reason": "token budget cap"}
    )
    assert r_pause.status_code == 200
    assert r_pause.json()["config"]["paused"] is True

    # dispatch_loop must not dequeue/launch while paused
    gs = GuardrailService(MemoryGuardrailStore(GuardrailConfig(paused=True)))
    assert run_once(None, None, None, None, None, guardrails=gs) == 0

    r_paused = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "while paused", "priority": 100},
    )
    assert r_paused.status_code == 429

    r_res = client.post("/api/v1/dev-agent/controls/resume", headers=h)
    assert r_res.status_code == 200
    assert r_res.json()["config"]["paused"] is False

    r_ok = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "after resume", "priority": 100},
    )
    assert r_ok.status_code == 200

    # MCP tools read and update controls
    upd_mcp = dev_agent_update_controls(max_daily_features=5, min_priority=100)
    assert upd_mcp["ok"] is True
    assert upd_mcp["config"]["maxDailyFeatures"] == 5
    got_mcp = dev_agent_get_controls()
    assert got_mcp["ok"] is True
    assert got_mcp["config"]["minPriority"] == 100

    # Invalid timezone is rejected with 400
    r_bad_tz = client.put("/api/v1/dev-agent/controls", headers=h, json={"timezone": "Mars/Olympus"})
    assert r_bad_tz.status_code == 400


def test_max_sessions_per_feature_and_work_retrigger_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(monkeypatch)
    h = _auth_hdr()
    r_upd = client.patch(
        "/api/v1/dev-agent/controls",
        headers=h,
        json={"maxSessionsPerFeature": 2, "minPriority": 50},
    )
    assert r_upd.status_code == 200

    # 2 sessions on same feature slug allowed, 3rd blocked with 429
    for repo in ("repo-1", "repo-2"):
        r_ok = client.post(
            "/api/v1/dev-agent/sessions",
            headers=h,
            json={"backend": "claude-code", "task": "impl x", "repo": repo, "slug": "feat-cap", "priority": 100},
        )
        assert r_ok.status_code == 200
    work_id = r_ok.json()["item"]["workId"]

    r_cap = client.post(
        "/api/v1/dev-agent/sessions",
        headers=h,
        json={"backend": "claude-code", "task": "impl x", "repo": "repo-3", "slug": "feat-cap", "priority": 100},
    )
    assert r_cap.status_code == 429

    # Pause guardrails and verify /work/{id}/retrigger returns 429 instead of 500
    client.post(f"/api/v1/dev-agent/sessions/{r_ok.json()['sessionId']}/cancel", headers=h)
    wi = client.app.state.deps.coding.work_store.get(work_id)
    assert wi is not None
    wi.stages["plan"].status = "failed"
    client.app.state.deps.coding.work_store.put(wi)
    client.post("/api/v1/dev-agent/controls/pause", headers=h, json={"reason": "freeze"})
    r_ret = client.post(
        f"/api/v1/dev-agent/work/{work_id}/retrigger",
        headers=h,
        json={"stage": "plan"},
    )
    assert r_ret.status_code == 429
