from __future__ import annotations

import hashlib
import hmac
import json
import os

import jwt
import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.intake.idempotency import IdempotencyStore
from am_dev_agent.adapters.intake.models import WorkRequest
from am_dev_agent.adapters.intake.service import WorkIntake
from am_dev_agent.adapters.merge.manager import MergeManager, StubPrOpener
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.temporal.coordinator import InProcessCoordinator
from am_dev_agent.app import create_app
from am_dev_agent.worker.activities import accept_work


SECRET = "test-webhook-secret"


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_OPENHANDS_LOCAL", "1")
    monkeypatch.setenv("DEV_AGENT_WEBHOOK_SECRET", SECRET)


def _hdr(sub: str, *roles: str) -> dict[str, str]:
    tok = jwt.encode(
        {"sub": sub, "realm_access": {"roles": list(roles)}},
        "dev",
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {tok}"}


def _sign(raw: bytes) -> str:
    return hmac.new(SECRET.encode("utf-8"), raw, hashlib.sha256).hexdigest()


def _app(tmp_path):
    store = MemorySessionStore()
    coding = CodingBackendRegistry(
        store=store,
        lease=MemoryRepoLease(),
        worktrees=GitWorktreeManager(root=tmp_path, enabled=False),
        tracker=ChangeTracker(),
        temporal=InProcessCoordinator(),
        spawn_queue=GlobalSpawnQueue(max_parallel=8, max_depth=100),
    )
    intake = WorkIntake(
        coding=coding,
        idempotency=IdempotencyStore(path=tmp_path / "idem.json"),
    )
    merge = MergeManager(
        store=store,
        tracker=ChangeTracker(),
        worktrees=coding.worktrees,
        pr_opener=StubPrOpener(),
        lease=coding.lease,
    )
    return TestClient(create_app(coding=coding, merge_mgr=merge, intake=intake)), intake


def test_webhook_accepts_valid_hmac(tmp_path) -> None:
    client, intake = _app(tmp_path)
    body = {
        "backend": "openhands",
        "task": "fix webhook bug",
        "repo": "demo-repo",
        "priority": 50,
        "idempotencyKey": "wh-1",
    }
    raw = json.dumps(body).encode("utf-8")
    r = client.post(
        "/api/v1/dev-agent/webhooks/work",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-AM-Signature": _sign(raw),
        },
    )
    assert r.status_code == 202, r.text
    assert r.json()["sessionId"]
    assert r.json()["source"] == "webhook"
    assert intake.source_counts()["webhook"] == 1


def test_webhook_rejects_bad_signature(tmp_path) -> None:
    client, _ = _app(tmp_path)
    body = {"backend": "openhands", "task": "x", "idempotencyKey": "wh-bad"}
    raw = json.dumps(body).encode("utf-8")
    r = client.post(
        "/api/v1/dev-agent/webhooks/work",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-AM-Signature": "deadbeef",
        },
    )
    assert r.status_code == 401


def test_webhook_idempotent_replay(tmp_path) -> None:
    client, _ = _app(tmp_path)
    body = {
        "backend": "openhands",
        "task": "same key twice",
        "repo": "demo-repo",
        "priority": 50,
        "idempotencyKey": "wh-dup",
    }
    raw = json.dumps(body).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-AM-Signature": _sign(raw),
    }
    r1 = client.post("/api/v1/dev-agent/webhooks/work", content=raw, headers=headers)
    r2 = client.post("/api/v1/dev-agent/webhooks/work", content=raw, headers=headers)
    assert r1.status_code == 202
    assert r2.status_code == 202
    assert r1.json()["sessionId"] == r2.json()["sessionId"]
    assert r2.json()["reused"] is True


def test_api_idempotency_key(tmp_path) -> None:
    client, intake = _app(tmp_path)
    h = _hdr("u1", "jarvis-operator")
    h["Idempotency-Key"] = "api-dup-1"
    body = {"backend": "openhands", "task": "api idem", "repo": "demo-repo"}
    r1 = client.post("/api/v1/dev-agent/sessions", headers=h, json=body)
    r2 = client.post("/api/v1/dev-agent/sessions", headers=h, json=body)
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json()["sessionId"] == r2.json()["sessionId"]
    assert r2.json()["reused"] is True
    assert intake.source_counts()["api"] == 1


def test_temporal_accept_work_activity(tmp_path) -> None:
    _, intake = _app(tmp_path)
    out = accept_work(
        intake,
        {
            "backend": "openhands",
            "task": "from temporal",
            "repo": "demo-repo",
            "priority": 50,
            "idempotencyKey": "tmp-1",
            "workflowId": "wf-1",
        },
    )
    assert out["sessionId"]
    assert out["source"] == "temporal"
    assert intake.source_counts()["temporal"] == 1
    # Replay
    out2 = accept_work(
        intake,
        {
            "backend": "openhands",
            "task": "from temporal",
            "repo": "demo-repo",
            "idempotencyKey": "tmp-1",
        },
    )
    assert out2["reused"] is True
    assert out2["sessionId"] == out["sessionId"]


def test_ownership_shows_ingress_and_sources(tmp_path) -> None:
    client, _ = _app(tmp_path)
    client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "own", "repo": "demo-repo"},
    )
    r = client.get(
        "/api/v1/dev-agent/ownership",
        headers=_hdr("u1", "jarvis-viewer"),
    )
    assert r.status_code == 200
    assert r.json()["policy"]["ingress"] == [
        "api",
        "webhook",
        "temporal",
        "mcp",
    ]
    assert "admittedBySource" in r.json()
