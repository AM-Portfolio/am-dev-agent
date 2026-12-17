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


def test_sse_stream_emits_events_and_keepalive_in_fs_mode(tmp_path, monkeypatch) -> None:
    from am_dev_agent.adapters.coding.runtime import append_event, configure_event_log

    monkeypatch.delenv("DEV_AGENT_EVENT_LOG", raising=False)
    configure_event_log(None)
    client, _coding = _client(tmp_path)
    t1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "sse", "repo": "demo-repo"},
    ).json()["item"]
    sid = t1["id"]
    append_event(sid, {"type": "marker", "text": "hello-sse"})
    seen: list[str] = []
    with client.stream(
        "GET",
        f"/api/v1/dev-agent/sessions/{sid}/events?stream=1",
        headers=_hdr("u1", "jarvis-viewer"),
    ) as resp:
        assert resp.headers["content-type"].startswith("text/event-stream")
        for line in resp.iter_lines():
            if line:
                seen.append(line)
            if any("hello-sse" in s for s in seen) and ": keepalive" in seen:
                break
            if len(seen) > 50:
                break
    configure_event_log(None)
    assert any(s.startswith("data: ") and "hello-sse" in s for s in seen)
    assert ": keepalive" in seen
