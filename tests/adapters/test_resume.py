from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from am_dev_agent.adapters.coding import checkpoint
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.limits import detect_limit
from am_dev_agent.adapters.coding.runtime import CodingRuntime, read_events
from am_dev_agent.app import create_app


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DEV_AGENT_BYPASS_AUTH", "1")
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_TEMPORAL_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_CHAT_MEMORY_SEED", "0")
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", "codex-stub")


def _session(tmp_path: Path, **kw) -> CodingSession:
    now = time.time()
    base = dict(
        id="code-res1",
        backend="codex",
        task="add the thing",
        status="running",
        requester="t",
        created_at=now,
        updated_at=now,
        worktree_path=str(tmp_path),
        slug="the-thing",
        branch="feature/the-thing",
    )
    base.update(kw)
    return CodingSession(**base)


def test_detect_limit_only_looks_at_the_tail() -> None:
    assert detect_limit(["working", "Claude usage limit reached, resets at 5pm"])
    assert detect_limit(["429 Too Many Requests"])
    assert detect_limit(["all good", "done"]) is None
    # talking about rate limits early in a long run must not count
    early = ["we should add a rate limit here"] + ["step"] * 40
    assert detect_limit(early) is None


def test_parse_todo(tmp_path: Path) -> None:
    pack = tmp_path / "docs" / "the-thing"
    pack.mkdir(parents=True)
    (pack / "TODO.md").write_text(
        "- [x] write schema\n- [ ] add endpoint\n* [X] tests\n- not a task\n",
        encoding="utf-8",
    )
    done, todo = checkpoint.parse_todo(str(tmp_path), "the-thing")
    assert done == ["write schema", "tests"]
    assert todo == ["add endpoint"]
    assert checkpoint.parse_todo(str(tmp_path), "missing") == ([], [])


def test_handoff_brief_lists_done_and_open_items(tmp_path: Path) -> None:
    pack = tmp_path / "docs" / "the-thing"
    pack.mkdir(parents=True)
    (pack / "TODO.md").write_text("- [x] schema\n- [ ] endpoint\n", encoding="utf-8")
    session = _session(tmp_path, logs=["last line from agent"])
    cp = checkpoint.write_checkpoint(session, reason="limit_hit", detail="quota", wip_sha=None)
    brief = checkpoint.build_handoff(session, cp)
    assert "Already done, do NOT redo" in brief and "- schema" in brief
    assert "continue with the first one" in brief and "- endpoint" in brief
    assert "last line from agent" in brief and "add the thing" in brief


def test_limit_stop_pauses_with_wip_commit_and_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "wt"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    if os.name == "nt":
        stub = tmp_path / "stub.cmd"
        stub.write_text(
            "@echo off\necho work> made.txt\necho Claude usage limit reached, resets at 5pm\nexit /b 1\n",
            encoding="utf-8",
        )
    else:
        stub = tmp_path / "stub.sh"
        stub.write_text(
            "#!/bin/sh\necho work > made.txt\necho 'Claude usage limit reached, resets at 5pm'\nexit 1\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))
    exited: list[str] = []
    runtime = CodingRuntime()
    runtime.on_exit = lambda s: exited.append(s.status)
    session = _session(tmp_path, worktree_path=str(repo), base_sha=base, status="queued")
    assert runtime.spawn(session) is not None
    deadline = time.time() + 15
    while time.time() < deadline and not exited:
        time.sleep(0.05)
    assert session.status == "paused"
    assert session.pause_reason == "limit_hit"
    assert exited == ["paused"]
    kinds = [e["type"] for e in read_events(session.id)]
    assert {"limit_hit", "checkpoint", "paused", "spawn_exit"} <= set(kinds)
    cp = checkpoint.read_checkpoint(session.id)
    assert cp and cp["reason"] == "limit_hit" and cp["wipCommit"]
    assert "made.txt" in _git(repo, "show", "--stat", "--format=", "HEAD")
    assert session.result is None  # a paused run is not a finished one


def test_plain_failure_still_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":
        stub = tmp_path / "stub.cmd"
        stub.write_text("@echo off\necho boom\nexit /b 2\n", encoding="utf-8")
    else:
        stub = tmp_path / "stub.sh"
        stub.write_text("#!/bin/sh\necho boom\nexit 2\n", encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))
    exited: list[str] = []
    runtime = CodingRuntime()
    runtime.on_exit = lambda s: exited.append(s.status)
    session = _session(tmp_path, status="queued")
    runtime.spawn(session)
    deadline = time.time() + 15
    while time.time() < deadline and not exited:
        time.sleep(0.05)
    assert session.status == "failed" and session.error == "exit_2"


def _hdr() -> dict[str, str]:
    tok = jwt.encode(
        {"sub": "u1", "realm_access": {"roles": ["jarvis-operator"]}}, "dev", algorithm="HS256"
    )
    return {"Authorization": f"Bearer {tok}"}


def test_resume_api_switches_backend_on_same_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    app = create_app()
    client = TestClient(app)
    reg = app.state.deps.coding
    r = client.post(
        "/api/v1/dev-agent/sessions",
        headers=_hdr(),
        json={"backend": "codex", "task": "smoke"},
    )
    sid = r.json()["item"]["id"]
    # not paused yet: resume is refused
    assert client.post(f"/api/v1/dev-agent/sessions/{sid}/resume", headers=_hdr()).status_code == 400
    s = reg.store.get(sid)
    s.status, s.pause_reason = "paused", "limit_hit"
    reg.store.put(s)
    r = client.post(
        f"/api/v1/dev-agent/sessions/{sid}/resume",
        headers=_hdr(),
        json={"backend": "openhands"},
    )
    assert r.status_code == 200, r.text
    item = r.json()["item"]
    assert item["id"] == sid and item["status"] == "running"
    assert item["backend"] == "openhands" and item["resumeCount"] == 1
    kinds = [e["type"] for e in read_events(sid)]
    assert "resumed" in kinds and "handoff" in kinds
    bad = client.post(
        f"/api/v1/dev-agent/sessions/{sid}/resume", headers=_hdr(), json={"backend": "nope"}
    )
    assert bad.status_code in (400, 404)


def test_recover_orphans_pauses_running_sessions_without_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    app = create_app()
    reg = app.state.deps.coding
    s = _session(tmp_path, id="code-orphan", status="running")
    reg.store.put(s)
    assert reg.recover_orphans() == []  # dry-run sessions never have a process
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "0")
    assert reg.recover_orphans() == ["code-orphan"]
    got = reg.store.get("code-orphan")
    assert got.status == "paused" and got.pause_reason == "worker_lost"
