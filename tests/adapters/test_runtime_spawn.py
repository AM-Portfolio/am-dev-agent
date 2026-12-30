from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from am_dev_agent.adapters.coding.ask_bridge import parse_ask_payload
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.runtime import CodingRuntime, read_events
from am_dev_agent.adapters.session_store.filesystem import FilesystemSessionStore
from am_dev_agent.adapters.session_policy.catalog import list_available_skills


def test_parse_ask_payload() -> None:
    line = 'DEV_AGENT_ASK: {"question":"Ship?","options":["yes","no"],"recommended":"yes","phase":"plan"}'
    ask = parse_ask_payload(line)
    assert ask is not None
    assert ask["question"] == "Ship?"
    assert ask["options"] == ["yes", "no"]
    assert ask["recommended"] == "yes"


def test_spawn_stub_writes_events(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    stub = tmp_path / ("stub.cmd" if os.name == "nt" else "stub.sh")
    if os.name == "nt":
        stub.write_text("@echo off\necho hello-from-stub\n", encoding="utf-8")
    else:
        stub.write_text("#!/bin/sh\necho hello-from-stub\n", encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))

    runtime = CodingRuntime()
    session = CodingSession(
        id="code-spawn1",
        backend="codex",
        task="echo task",
        status="queued",
        requester="t",
        created_at=time.time(),
        updated_at=time.time(),
        worktree_path=str(tmp_path),
    )
    handle = runtime.spawn(session)
    assert handle is not None
    assert session.status == "running"
    deadline = time.time() + 5
    while time.time() < deadline:
        ev = read_events(session.id)
        if any(e.get("type") == "spawn_exit" for e in ev):
            break
        time.sleep(0.05)
    events = read_events(session.id)
    assert any(e.get("type") == "spawn_start" for e in events)
    assert any(
        e.get("type") == "stdout" and "hello-from-stub" in str(e.get("line"))
        for e in events
    )


def test_filesystem_store_survives_reload(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    store = FilesystemSessionStore(root=tmp_path / "sessions")
    session = CodingSession(
        id="code-persist1",
        backend="codex",
        task="keep me",
        status="waiting_for_user",
        requester="u",
        created_at=1.0,
        updated_at=1.0,
        context_seed="seed",
        cache_hits=["k1"],
    )
    from am_dev_agent.adapters.session_policy.policy import PendingPrompt

    session.pending_prompt = PendingPrompt(
        question="ok?",
        options=["a", "b"],
        recommended="a",
        phase="plan",
    )
    store.put(session)

    store2 = FilesystemSessionStore(root=tmp_path / "sessions")
    loaded = store2.get("code-persist1")
    assert loaded is not None
    assert loaded.task == "keep me"
    assert loaded.context_seed == "seed"
    assert loaded.cache_hits == ["k1"]
    assert loaded.pending_prompt is not None
    assert loaded.pending_prompt.question == "ok?"


def test_catalog_scan(tmp_path) -> None:
    skill = tmp_path / "am-mcp"
    skill.mkdir()
    (skill / "SKILL.md").write_text("# am-mcp\n", encoding="utf-8")
    names = list_available_skills(root=tmp_path)
    assert "am-mcp" in names


def test_parse_stream_json_line_extracts_text_and_tools() -> None:
    from am_dev_agent.adapters.coding.runtime import parse_stream_json_line

    line = (
        '{"type":"assistant","message":{"content":['
        '{"type":"text","text":"reading README"},'
        '{"type":"tool_use","name":"Read","input":{}}]}}'
    )
    assert parse_stream_json_line(line) == (["reading README"], ["Read"])
    assert parse_stream_json_line('{"type":"system"}') == ([], [])
    assert parse_stream_json_line("plain text line") is None


def test_spawn_logs_duration_and_hub(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    stub = tmp_path / ("stub.cmd" if os.name == "nt" else "stub.sh")
    if os.name == "nt":
        stub.write_text("@echo off\necho hi\n", encoding="utf-8")
    else:
        stub.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))
    runtime = CodingRuntime()
    session = CodingSession(
        id="code-dur1", backend="codex", task="t", status="queued", requester="t",
        created_at=time.time(), updated_at=time.time(), worktree_path=str(tmp_path),
    )
    handle = runtime.spawn(session)
    assert handle is not None and handle.thread is not None
    handle.thread.join(timeout=5)
    exit_ev = [e for e in read_events(session.id) if e.get("type") == "spawn_exit"]
    assert exit_ev and "duration_sec" in exit_ev[0]


def test_spawn_captures_phase_result(tmp_path, monkeypatch) -> None:
    from am_dev_agent.adapters.session_policy.policy import default_session_policy

    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    line = 'DEV_AGENT_RESULT: {"review":{"verdict":"approve","findings":[]}}'
    stub = tmp_path / ("stub.cmd" if os.name == "nt" else "stub.sh")
    if os.name == "nt":
        stub.write_text(f"@echo off\necho {line}\n", encoding="utf-8")
    else:
        stub.write_text(f"#!/bin/sh\necho '{line}'\n", encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))
    session = CodingSession(
        id="code-res1", backend="codex", task="t", status="queued", requester="t",
        created_at=time.time(), updated_at=time.time(), worktree_path=str(tmp_path),
        slug="s", branch="feature/s",
    )
    session.session_policy = default_session_policy(phase="review")
    handle = CodingRuntime().spawn(session)
    assert handle is not None and handle.thread is not None
    handle.thread.join(timeout=5)
    assert session.result is not None
    assert session.result["kind"] == "review" and session.result["source"] == "cli"
    assert session.result["review"]["verdict"] == "approve"
    assert session.result["branch"] == "feature/s"
    assert any(e.get("type") == "phase_result" for e in read_events(session.id))


def test_antigravity_agy_command_line(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    stub = tmp_path / ("agy.cmd" if os.name == "nt" else "agy.sh")
    if os.name == "nt":
        stub.write_text("@echo off\necho ARGS %*\n", encoding="utf-8")
    else:
        stub.write_text('#!/bin/sh\necho "ARGS $*"\n', encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_ANTIGRAVITY_BIN", str(stub))
    session = CodingSession(
        id="code-agy1",
        backend="antigravity",
        task="hello",
        status="queued",
        requester="t",
        created_at=time.time(),
        updated_at=time.time(),
        worktree_path=str(tmp_path),
    )
    assert CodingRuntime().spawn(session) is not None
    deadline = time.time() + 5
    while time.time() < deadline:
        if any(e.get("type") == "spawn_exit" for e in read_events(session.id)):
            break
        time.sleep(0.05)
    lines = [str(e.get("line")) for e in read_events(session.id) if e.get("type") == "stdout"]
    joined = " ".join(lines)
    assert "-p hello" in joined
    assert "--dangerously-skip-permissions" in joined
    assert "--skip-trust" not in joined


def _seeded_session(tmp_path, sid: str, seed: str | None, task: str = "do the thing") -> CodingSession:
    return CodingSession(
        id=sid, backend="codex", task=task, status="queued", requester="t",
        created_at=time.time(), updated_at=time.time(), worktree_path=str(tmp_path),
        context_seed=seed,
    )


def test_compose_prompt_contains_seed_and_task(tmp_path) -> None:
    from am_dev_agent.adapters.coding.runtime import compose_prompt

    s = _seeded_session(tmp_path, "c1", "# seed\n## Skill routing (mandatory)\nuse skills\n")
    out = compose_prompt(s, None)
    assert "## Skill routing (mandatory)" in out
    assert out.endswith("## Task\ndo the thing")


def test_compose_prompt_resume_is_unchanged(tmp_path) -> None:
    from am_dev_agent.adapters.coding.runtime import compose_prompt

    s = _seeded_session(tmp_path, "c2", "# seed\n")
    assert compose_prompt(s, "Continue where you stopped.") == "Continue where you stopped."


def test_compose_prompt_no_seed_is_task(tmp_path) -> None:
    from am_dev_agent.adapters.coding.runtime import compose_prompt

    assert compose_prompt(_seeded_session(tmp_path, "c3", None), None) == "do the thing"
    assert compose_prompt(_seeded_session(tmp_path, "c4", "  \n"), None) == "do the thing"


def test_compose_prompt_trim_keeps_contract(tmp_path) -> None:
    from am_dev_agent.adapters.coding.runtime import SEED_MAX_CHARS, compose_prompt

    seed = (
        "# seed\n## Skill routing (mandatory)\nroute\n"
        "## Prior analysis\n" + ("x" * 20000) + "\n"
        "## Output contract (review)\nDEV_AGENT_RESULT: {}\n"
    )
    out = compose_prompt(_seeded_session(tmp_path, "c5", seed), None)
    assert "## Skill routing (mandatory)" in out
    assert "## Output contract (review)" in out
    assert "## Prior analysis" not in out
    assert len(out) <= SEED_MAX_CHARS + len("\n\n## Task\ndo the thing")


def test_spawn_passes_seed_to_cli_and_logs_prompt(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    stub = tmp_path / ("echoargs.cmd" if os.name == "nt" else "echoargs.sh")
    if os.name == "nt":
        stub.write_text("@echo off\necho ARGS %1\n", encoding="utf-8")
    else:
        stub.write_text('#!/bin/sh\necho "ARGS $1"\n', encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))
    s = _seeded_session(tmp_path, "code-seed1", "# seed\n## Skill routing (mandatory)\nuse skills\n")
    handle = CodingRuntime().spawn(s)
    assert handle is not None and handle.thread is not None
    handle.thread.join(timeout=5)
    sent = [e for e in read_events(s.id) if e.get("type") == "prompt_sent"]
    assert len(sent) == 1
    assert "## Skill routing (mandatory)" in sent[0]["prompt"]
    assert sent[0]["prompt"].endswith("## Task\ndo the thing")
    assert sent[0]["chars"] == len(sent[0]["prompt"])
