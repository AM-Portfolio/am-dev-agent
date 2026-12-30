from __future__ import annotations

import jwt
import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.merge.manager import MergeManager, StubPrOpener
from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.temporal.coordinator import InProcessCoordinator
from am_dev_agent.app import create_app
from am_dev_agent.shared.errors import BadRequestError


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_OPENHANDS_LOCAL", "1")


def _hdr(sub: str, *roles: str) -> dict[str, str]:
    tok = jwt.encode(
        {"sub": sub, "realm_access": {"roles": list(roles)}},
        "dev",
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {tok}"}


def _client(tmp_path):
    store = MemorySessionStore()
    lease = MemoryRepoLease()
    worktrees = GitWorktreeManager(root=tmp_path, enabled=False)
    coding = CodingBackendRegistry(
        store=store,
        lease=lease,
        worktrees=worktrees,
        tracker=ChangeTracker(),
        temporal=InProcessCoordinator(),
        spawn_queue=GlobalSpawnQueue(max_parallel=8, max_depth=100),
    )
    merge = MergeManager(
        store=store,
        tracker=ChangeTracker(),
        worktrees=worktrees,
        pr_opener=StubPrOpener(),
        lease=lease,
    )
    return TestClient(create_app(coding=coding, merge_mgr=merge)), coding


def test_review_gate_blocks_merge_queue(tmp_path) -> None:
    client, coding = _client(tmp_path)
    t1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "implement login endpoint", "repo": "demo-repo"},
    ).json()["item"]
    q = client.post(
        "/api/v1/dev-agent/merge-queue",
        headers=_hdr("u1", "jarvis-operator"),
        json={"session_id": t1["id"]},
    )
    assert q.status_code == 400
    assert "review" in q.json()["detail"].lower()

    rc = client.post(
        f"/api/v1/dev-agent/sessions/{t1['id']}/review-complete",
        headers=_hdr("u1", "jarvis-operator"),
        json={},
    )
    assert rc.status_code == 200
    q2 = client.post(
        "/api/v1/dev-agent/merge-queue",
        headers=_hdr("u1", "jarvis-operator"),
        json={"session_id": t1["id"]},
    )
    assert q2.status_code == 200
    assert q2.json()["item"]["mergeState"] == "awaiting_human_merge"


def test_events_endpoint_and_ownership_queue(tmp_path) -> None:
    client, coding = _client(tmp_path)
    t1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "events", "repo": "demo-repo"},
    ).json()["item"]
    ev = client.get(
        f"/api/v1/dev-agent/sessions/{t1['id']}/events",
        headers=_hdr("u1", "jarvis-viewer"),
    )
    assert ev.status_code == 200
    assert "items" in ev.json()
    own = client.get(
        "/api/v1/dev-agent/ownership",
        headers=_hdr("u1", "jarvis-viewer"),
    )
    assert own.status_code == 200
    assert "queue" in own.json()
    assert "queued" in own.json()["queue"]


def test_queue_rejects_when_full(tmp_path) -> None:
    q = GlobalSpawnQueue(max_parallel=1, max_depth=1)
    q.admit("a")
    with pytest.raises(BadRequestError):
        q.admit("b")


def test_prompt_endpoint_preview_and_404(tmp_path) -> None:
    client, _coding = _client(tmp_path)
    t1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "claude-code", "task": "review the diff", "repo": "demo-repo", "phase": "review"},
    ).json()["item"]
    res = client.get(
        f"/api/v1/dev-agent/sessions/{t1['id']}/prompt", headers=_hdr("u1", "jarvis-viewer")
    )
    assert res.status_code == 200
    body = res.json()
    assert body["sent"] is False  # dry run: preview of what a spawn would send
    assert "## Skill routing (mandatory)" in body["prompt"]
    assert "## Output contract (review)" in body["prompt"]
    assert body["prompt"].endswith("## Task\nreview the diff")
    missing = client.get(
        "/api/v1/dev-agent/sessions/code-nope/prompt", headers=_hdr("u1", "jarvis-viewer")
    )
    assert missing.status_code == 404


def test_sse_endpoint_streams_events_and_keepalive_in_fs_mode(tmp_path, monkeypatch) -> None:
    from am_dev_agent.adapters.coding.runtime import append_event, configure_event_log

    monkeypatch.delenv("DEV_AGENT_EVENT_LOG", raising=False)
    monkeypatch.setenv("DEV_AGENT_SSE_IDLE_SEC", "0.8")
    monkeypatch.setenv("DEV_AGENT_SSE_KEEPALIVE_SEC", "0")
    configure_event_log(None)
    client, _coding = _client(tmp_path)
    sid = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "sse", "repo": "demo-repo"},
    ).json()["item"]["id"]
    append_event(sid, {"type": "marker", "text": "hello-sse"})
    with client.stream(
        "GET",
        f"/api/v1/dev-agent/sessions/{sid}/events?stream=1",
        headers=_hdr("u1", "jarvis-viewer"),
    ) as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        lines = [ln for ln in resp.iter_lines() if ln]  # ends when idle limit is hit
    configure_event_log(None)
    assert any(ln.startswith("data: ") and "hello-sse" in ln for ln in lines)
    assert ": keepalive" in lines
