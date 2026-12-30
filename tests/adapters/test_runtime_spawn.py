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
    assert session.started_at is not None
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


def _claude_run(tmp_path, monkeypatch, line: str) -> CodingSession:
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_SKILL_GATE", "0")
    monkeypatch.delenv("DEV_AGENT_CLAUDE_STREAM_JSON", raising=False)
    for name in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    out = tmp_path / "out.txt"
    out.write_text(line + "\n", encoding="utf-8")
    stub = tmp_path / ("claude.cmd" if os.name == "nt" else "claude.sh")
    if os.name == "nt":
        stub.write_text(f'@echo off\ntype "{out}"\n', encoding="utf-8")
    else:
        stub.write_text(f'#!/bin/sh\ncat "{out}"\n', encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CLAUDE_BIN", str(stub))
    return CodingSession(
        id="code-cost1", backend="claude-code", task="t", status="queued", requester="t",
        created_at=time.time(), updated_at=time.time(), worktree_path=str(tmp_path),
    )


def _run_to_exit(session: CodingSession) -> None:
    handle = CodingRuntime().spawn(session)
    assert handle is not None and handle.thread is not None
    handle.thread.join(timeout=10)
    assert not handle.thread.is_alive()


def test_spawn_records_cost_without_langfuse(tmp_path, monkeypatch) -> None:
    session = _claude_run(
        tmp_path, monkeypatch,
        '{"type":"result","total_cost_usd":0.5,"num_turns":3,"duration_ms":1000}',
    )
    _run_to_exit(session)
    assert (session.cost_usd, session.turns, session.duration_ms) == (0.5, 3, 1000)
    assert session.cost_partial is False
    _run_to_exit(session)  # a resume adds its segment
    assert (session.cost_usd, session.turns, session.duration_ms) == (1.0, 6, 2000)


def test_spawn_without_a_result_line_is_partial(tmp_path, monkeypatch) -> None:
    session = _claude_run(tmp_path, monkeypatch, '{"type":"system"}')
    _run_to_exit(session)
    assert session.cost_usd is None and session.cost_partial is True


def test_spawn_without_a_stream_is_partial(tmp_path, monkeypatch) -> None:
    session = _claude_run(tmp_path, monkeypatch, "plain text")
    monkeypatch.setenv("DEV_AGENT_CLAUDE_STREAM_JSON", "0")
    _run_to_exit(session)
    assert session.cost_usd is None and session.cost_partial is True


@pytest.mark.parametrize("source, resumes, partial", [
    (None, 1, True),  # written before run metrics: the earlier segments were never measured
    (None, 0, False),
    ("api", 1, False),
])
def test_a_resume_of_an_old_row_is_partial(tmp_path, monkeypatch, source, resumes, partial) -> None:
    session = _claude_run(tmp_path, monkeypatch, '{"type":"result","total_cost_usd":0.5}')
    session.source, session.resume_count = source, resumes
    _run_to_exit(session)
    assert session.cost_usd == 0.5 and session.cost_partial is partial


def test_a_result_line_without_a_cost_is_partial(tmp_path, monkeypatch) -> None:
    session = _claude_run(tmp_path, monkeypatch, '{"type":"result","num_turns":3}')
    _run_to_exit(session)
    assert session.cost_usd is None and session.turns == 3
    assert session.cost_partial is True


def test_an_unmeasured_run_after_a_measured_one_is_partial(tmp_path, monkeypatch) -> None:
    session = _claude_run(tmp_path, monkeypatch, "plain text")
    monkeypatch.setenv("DEV_AGENT_CLAUDE_STREAM_JSON", "0")
    session.cost_usd = 1.0  # an earlier segment
    _run_to_exit(session)
    assert session.cost_usd == 1.0 and session.cost_partial is True


def _seeded_session(
    tmp_path, sid: str, seed: str | None, task: str = "do the thing", backend: str = "claude-code"
) -> CodingSession:
    return CodingSession(
        id=sid, backend=backend, task=task, status="queued", requester="t",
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

    for sid, seed in (("c3", None), ("c4", "  \n")):
        s = _seeded_session(tmp_path, sid, seed, backend="codex")
        assert compose_prompt(s, None) == "do the thing"


def test_compose_prompt_other_clis_get_the_bare_task(tmp_path) -> None:
    from am_dev_agent.adapters.coding.runtime import compose_prompt

    s = _seeded_session(tmp_path, "c6", "# seed\n## Skill routing (mandatory)\n", backend="codex")
    assert compose_prompt(s, None) == "do the thing"  # the seed reaches it by environment


def test_spawn_logs_the_prompt_codex_gets_the_bare_task(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    stub = tmp_path / ("echoargs.cmd" if os.name == "nt" else "echoargs.sh")
    if os.name == "nt":
        stub.write_text("@echo off\necho ARGS %1\n", encoding="utf-8")
    else:
        stub.write_text('#!/bin/sh\necho "ARGS $1"\n', encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", str(stub))
    s = _seeded_session(
        tmp_path, "code-seed1", "# seed\n## Skill routing (mandatory)\nuse skills\n", backend="codex"
    )
    handle = CodingRuntime().spawn(s)
    assert handle is not None and handle.thread is not None
    handle.thread.join(timeout=5)
    sent = [e for e in read_events(s.id) if e.get("type") == "prompt_sent"]
    assert len(sent) == 1
    assert sent[0]["prompt"] == "do the thing"
    assert sent[0]["chars"] == len(sent[0]["prompt"])


def test_spawn_claude_prompt_has_seed_then_task(tmp_path, monkeypatch) -> None:
    session = _claude_run(tmp_path, monkeypatch, '{"type":"result"}')
    session.context_seed = "# seed\n## Skill routing (mandatory)\nuse skills\n"
    session.task = "do the thing"
    _run_to_exit(session)
    sent = [e for e in read_events(session.id) if e.get("type") == "prompt_sent"]
    assert len(sent) == 1
    assert "## Skill routing (mandatory)" in sent[0]["prompt"]
    assert sent[0]["prompt"].endswith("## Task\ndo the thing")
