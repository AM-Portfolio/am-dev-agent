from __future__ import annotations

import jwt
import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.intake.idempotency import IdempotencyStore
from am_dev_agent.adapters.intake.service import WorkIntake
from am_dev_agent.adapters.merge.manager import MergeManager, StubPrOpener
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.temporal.coordinator import InProcessCoordinator
from am_dev_agent.app import create_app


pytest.importorskip("mcp")


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_OPENHANDS_LOCAL", "1")
    monkeypatch.setenv("DEV_AGENT_MCP_ENABLED", "1")


def _hdr(sub: str, *roles: str) -> dict[str, str]:
    tok = jwt.encode(
        {"sub": sub, "realm_access": {"roles": list(roles)}},
        "dev",
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {tok}"}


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
    app = create_app(coding=coding, merge_mgr=merge, intake=intake)
    return TestClient(app), intake, app


def _mcp_route_names(app) -> list[str]:
    return [getattr(r, "name", "") for r in app.router.routes]


def test_mcp_mounts_when_enabled(tmp_path) -> None:
    _client, _intake, app = _app(tmp_path)
    names = _mcp_route_names(app)
    assert any(n.startswith("dev_agent_mcp") for n in names)


def test_mcp_disabled_skips_mount(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEV_AGENT_MCP_ENABLED", "0")
    _client, _intake, app = _app(tmp_path)
    names = _mcp_route_names(app)
    assert not any(n.startswith("dev_agent_mcp") for n in names)


def test_mcp_start_session_visible_on_rest(tmp_path) -> None:
    from am_dev_agent.mcp.tools import (
        dev_agent_ownership,
        dev_agent_start_session,
    )

    client, intake, _app_obj = _app(tmp_path)
    hdr = _hdr("mcp-op", "jarvis-operator")
    out = dev_agent_start_session(
        backend="openhands",
        task="fix via mcp",
        repo="demo-repo",
        idempotency_key="mcp-1",
    )
    assert out["ok"] is True
    sid = out["sessionId"]
    assert out["source"] == "mcp"
    assert intake.source_counts()["mcp"] == 1

    r = client.get(f"/api/v1/dev-agent/sessions/{sid}", headers=hdr)
    assert r.status_code == 200
    assert r.json()["item"]["id"] == sid
    assert r.json()["item"]["task"].startswith("fix via mcp\n\nStage requirements (plan):")

    own = client.get("/api/v1/dev-agent/ownership", headers=hdr)
    assert own.status_code == 200
    assert own.json()["admittedBySource"]["mcp"] >= 1
    assert "mcp" in own.json()["policy"]["ingress"]

    mcp_own = dev_agent_ownership(repo="demo-repo")
    assert any(i["sessionId"] == sid for i in mcp_own["items"])


def test_mcp_idempotency_reuses_session(tmp_path) -> None:
    from am_dev_agent.mcp.tools import dev_agent_start_session

    client, intake, _ = _app(tmp_path)
    hdr = _hdr("mcp-op", "jarvis-operator")
    a = dev_agent_start_session(
        backend="openhands",
        task="same key",
        idempotency_key="mcp-idem-1",
    )
    b = dev_agent_start_session(
        backend="openhands",
        task="same key again",
        idempotency_key="mcp-idem-1",
    )
    assert a["sessionId"] == b["sessionId"]
    assert b["reused"] is True
    assert intake.source_counts()["mcp"] == 1

    # Same key via REST also reuses
    r = client.post(
        "/api/v1/dev-agent/sessions",
        json={"backend": "openhands", "task": "via api"},
        headers={**hdr, "Idempotency-Key": "mcp-idem-1"},
    )
    assert r.status_code == 200
    assert r.json()["sessionId"] == a["sessionId"]
    assert r.json()["reused"] is True


def test_mcp_start_takes_a_pinned_commit_and_no_push(tmp_path) -> None:
    from am_dev_agent.mcp.tools import dev_agent_start_session

    _client, _intake, app = _app(tmp_path)
    bad = dev_agent_start_session(backend="openhands", task="t", base_sha="main")
    assert bad["ok"] is False and "commit" in bad["error"]
    out = dev_agent_start_session(
        backend="openhands", task="pinned", repo="demo-repo", base_sha="a" * 40, no_push=True
    )
    stored = app.state.deps.coding.store.get(out["sessionId"])
    assert stored.no_push is True and stored.start_commit == "a" * 40
