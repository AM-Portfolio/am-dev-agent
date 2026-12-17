from __future__ import annotations

import os

import jwt
import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.change_tracker.overlap import OverlapClass, classify_overlap
from am_dev_agent.adapters.change_tracker.tracker import ChangeSet, ChangeTracker
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.merge.manager import MergeManager, StubPrOpener
from am_dev_agent.adapters.repo_lease.memory import MemoryRepoLease
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.temporal.coordinator import InProcessCoordinator
from am_dev_agent.app import create_app


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_OPENHANDS_LOCAL", "1")
    monkeypatch.setenv("DEV_AGENT_HERMES_LOCAL", "1")
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_TEMPORAL_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_REPO_PARALLEL_MAX", "3")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    stub = bin_dir / ("codex-stub.cmd" if os.name == "nt" else "codex-stub")
    stub.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n", encoding="utf-8")
    if os.name != "nt":
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))


def _hdr(sub: str, *roles: str) -> dict[str, str]:
    tok = jwt.encode(
        {"sub": sub, "realm_access": {"roles": list(roles)}},
        "dev",
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {tok}"}


def _app_client(tmp_path):
    store = MemorySessionStore()
    lease = MemoryRepoLease()
    worktrees = GitWorktreeManager(root=tmp_path, enabled=False)
    tracker = ChangeTracker()
    temporal = InProcessCoordinator()
    coding = CodingBackendRegistry(
        store=store,
        lease=lease,
        worktrees=worktrees,
        tracker=tracker,
        temporal=temporal,
    )
    opener = StubPrOpener()

    def _on_rebase(merged, peer) -> None:
        temporal.signal_base_advanced(peer.id, from_session=merged.id)

    merge = MergeManager(
        store=store,
        tracker=tracker,
        worktrees=worktrees,
        pr_opener=opener,
        lease=lease,
        on_peer_rebase_required=_on_rebase,
    )
    return TestClient(create_app(coding=coding, merge_mgr=merge)), coding, merge, opener, temporal


def test_two_sessions_distinct_worktrees(tmp_path) -> None:
    client, coding, *_ = _app_client(tmp_path)
    r1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "fix qa", "repo": "demo-repo"},
    )
    r2 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "codex", "task": "add feature", "repo": "demo-repo"},
    )
    assert r1.status_code == 200
    assert r2.status_code == 200
    p1 = r1.json()["item"]["worktreePath"]
    p2 = r2.json()["item"]["worktreePath"]
    assert p1 and p2
    assert p1 != p2


def test_overlap_independent_vs_hard() -> None:
    a = ChangeSet(files=["a.py"], symbols=["foo"], contracts=[])
    b = ChangeSet(files=["b.py"], symbols=["bar"], contracts=[])
    assert classify_overlap(a, b) == OverlapClass.independent

    c = ChangeSet(files=["a.py"], symbols=["foo"], contracts=[])
    d = ChangeSet(files=["a.py"], symbols=["foo"], contracts=[])
    assert classify_overlap(c, d) == OverlapClass.hard_conflict

    e = ChangeSet(files=["ctl.java"], symbols=[], contracts=[])
    f = ChangeSet(files=["ctl.java"], symbols=["other"], contracts=[])
    assert classify_overlap(e, f) == OverlapClass.soft_overlap


def test_t1_merge_independent_does_not_stop_t2(tmp_path) -> None:
    client, coding, merge, opener, temporal = _app_client(tmp_path)
    t1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "done task", "repo": "demo-repo"},
    ).json()["item"]
    t2 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "codex", "task": "still running", "repo": "demo-repo"},
    ).json()["item"]

    s1 = coding.get_session(t1["id"])
    s2 = coding.get_session(t2["id"])
    assert s1 and s2
    s1.changed_files = ["a.py"]
    s1.touched_symbols = ["alpha"]
    s1.flags.append("review_complete")
    s2.changed_files = ["b.py"]
    s2.touched_symbols = ["beta"]

    q = client.post(
        "/api/v1/dev-agent/merge-queue",
        headers=_hdr("u1", "jarvis-operator"),
        json={"session_id": t1["id"]},
    )
    assert q.status_code == 200
    assert q.json()["item"]["mergeState"] == "awaiting_human_merge"
    assert q.json()["item"]["prUrl"]
    assert opener.opened and opener.opened[0]["merged"] is False

    still = coding.get_session(t2["id"])
    assert still is not None
    assert still.status == "running"
    assert "rebase_required" not in still.flags


def test_t1_merged_conflicting_marks_t2_rebase(tmp_path) -> None:
    client, coding, merge, opener, temporal = _app_client(tmp_path)
    t1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "shared api", "repo": "demo-repo"},
    ).json()["item"]
    t2 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "codex", "task": "uses same api", "repo": "demo-repo"},
    ).json()["item"]
    s1 = coding.get_session(t1["id"])
    s2 = coding.get_session(t2["id"])
    assert s1 and s2
    s1.changed_files = ["api/routes.py"]
    s1.touched_symbols = ["createBooking"]
    s1.touched_contracts = ["api/routes.py"]
    s1.flags.append("review_complete")
    s2.changed_files = ["api/routes.py"]
    s2.touched_symbols = ["createBooking"]
    s2.touched_contracts = ["api/routes.py"]

    client.post(
        "/api/v1/dev-agent/merge-queue",
        headers=_hdr("u1", "jarvis-operator"),
        json={"session_id": t1["id"]},
    )
    # T2 still running with rebase_required from hard conflict at enqueue
    peer = coding.get_session(t2["id"])
    assert peer is not None
    assert peer.status == "running"
    assert "rebase_required" in peer.flags

    m = client.post(
        f"/api/v1/dev-agent/merge-queue/{t1['id']}/human-merged",
        headers=_hdr("u1", "jarvis-operator"),
    )
    assert m.status_code == 200
    assert m.json()["item"]["mergeState"] == "merged"
    assert any(s["signal"] == "base_advanced" for s in temporal.signals)

    rb = client.post(
        f"/api/v1/dev-agent/sessions/{t2['id']}/rebase",
        headers=_hdr("u1", "jarvis-operator"),
    )
    assert rb.status_code == 200
    assert "rebase_required" not in rb.json()["item"]["flags"]


def test_human_merged_deletes_worktree_and_releases_lease(tmp_path) -> None:
    client, coding, merge, *_ = _app_client(tmp_path)
    t1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "cleanup me", "repo": "demo-repo"},
    ).json()["item"]
    wt = t1["worktreePath"]
    assert wt
    from pathlib import Path

    assert Path(wt).exists()
    s = coding.get_session(t1["id"])
    assert s is not None
    s.flags.append("review_complete")
    client.post(
        "/api/v1/dev-agent/merge-queue",
        headers=_hdr("u1", "jarvis-operator"),
        json={"session_id": t1["id"]},
    )
    m = client.post(
        f"/api/v1/dev-agent/merge-queue/{t1['id']}/human-merged",
        headers=_hdr("u1", "jarvis-operator"),
        json={"confirmed": True},
    )
    assert m.status_code == 200, m.text
    body = m.json()["item"]
    assert body["mergeState"] == "merged"
    assert body["worktreePath"] is None
    assert not Path(wt).exists()
    assert any("worktree_cleaned_after_merge" in line for line in coding.get_session(t1["id"]).logs)  # type: ignore[union-attr]
    # Lease freed for the merged session
    assert all(r.session_id != t1["id"] for r in coding.lease.occupants("demo-repo"))


def test_cancel_clears_worktree_path(tmp_path) -> None:
    client, coding, *_ = _app_client(tmp_path)
    t1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "codex", "task": "cancel wt", "repo": "demo-repo"},
    ).json()["item"]
    wt = t1["worktreePath"]
    from pathlib import Path

    assert Path(wt).exists()
    c = client.post(
        f"/api/v1/dev-agent/sessions/{t1['id']}/cancel",
        headers=_hdr("u1", "jarvis-operator"),
    )
    assert c.status_code == 200
    assert c.json()["item"]["worktreePath"] is None
    assert not Path(wt).exists()


def test_merge_manager_never_sets_merged_flag_on_pr(tmp_path) -> None:
    client, coding, _, opener, _ = _app_client(tmp_path)
    t1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "pr only", "repo": "demo-repo"},
    ).json()["item"]
    s = coding.get_session(t1["id"])
    assert s is not None
    s.flags.append("review_complete")
    client.post(
        "/api/v1/dev-agent/merge-queue",
        headers=_hdr("u1", "jarvis-operator"),
        json={"session_id": t1["id"]},
    )
    assert all(row.get("merged") is False for row in opener.opened)


def test_ownership_view(tmp_path) -> None:
    client, *_ = _app_client(tmp_path)
    client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "own", "repo": "demo-repo"},
    )
    r = client.get(
        "/api/v1/dev-agent/ownership",
        params={"repo": "demo-repo"},
        headers=_hdr("u1", "jarvis-viewer"),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["policy"]["sharedWorkingDirectory"] is False
    assert body["policy"]["mergeAuthority"] == "human-only"
    assert len(body["items"]) >= 1


def test_real_worktrees_when_enabled(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "1")
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    import subprocess

    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "dev@test"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "dev"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )
    # create develop
    subprocess.run(
        ["git", "branch", "-M", "develop"], cwd=repo, check=True, capture_output=True
    )

    store = MemorySessionStore()
    worktrees = GitWorktreeManager(root=tmp_path, enabled=True, base_branch="develop")
    coding = CodingBackendRegistry(
        store=store,
        lease=MemoryRepoLease(),
        worktrees=worktrees,
        tracker=ChangeTracker(),
        temporal=InProcessCoordinator(),
    )
    client = TestClient(
        create_app(
            coding=coding,
            merge_mgr=MergeManager(
                store=store,
                tracker=ChangeTracker(),
                worktrees=worktrees,
                pr_opener=StubPrOpener(),
            ),
        )
    )
    r1 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "openhands", "task": "wt a", "repo": "demo-repo"},
    )
    r2 = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr("u1", "jarvis-operator"),
        json={"backend": "codex", "task": "wt b", "repo": "demo-repo"},
    )
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200, r2.text
    assert r1.json()["item"]["worktreePath"] != r2.json()["item"]["worktreePath"]
    assert r1.json()["item"]["baseSha"] not in {None, "dry-run"}
