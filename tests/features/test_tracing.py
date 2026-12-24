"""One Langfuse trace per session: tools, skills, rules, gate blocks, cost. Nothing secret leaves."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from am_dev_agent.adapters.coding import tracing
from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.coding.stream_detail import mask
from am_dev_agent.adapters.dispatch import job_manifest
from am_dev_agent.adapters.session_policy.policy import default_session_policy

TOKEN = "ghp_" + "a" * 36


def _use(use_id, name, **inputs):
    return json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": use_id, "name": name, "input": inputs}]}})


def _done(use_id, text="ok", error=False):
    return json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": use_id, "content": text, "is_error": error}]}})


@pytest.fixture
def sent(monkeypatch, tmp_path):
    monkeypatch.setenv("DEV_AGENT_SKILL_GATE", "1")
    monkeypatch.setenv("LANGFUSE_HOST", "http://lf.test/")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk")
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "am-secrets.md").write_text("x", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    calls = []

    class _Reply:
        status_code = 207

        def json(self):
            return {"errors": []}

    def post(url, **kw):
        calls.append((url, kw))
        return _Reply()

    monkeypatch.setattr(tracing.requests, "post", post)
    return calls


def _session(phase="implement"):
    s = new_remote_session(session_id="code-t", backend="claude-code", requester="u",
                           task=f"add a function, token {TOKEN}", repo="am-x", slug="x")
    s.session_policy = default_session_policy(phase=phase)
    s.work_id, s.status = "work-1", "coding_done"
    s.used_skills, s.loaded_skills = [], []
    return s


def _batch(calls, kind):
    return [e["body"] for e in calls[-1][1]["json"]["batch"] if e["type"] == kind]


def test_a_run_becomes_one_trace_with_tools_skills_rules_and_cost(sent):
    for line in (
        _use("1", "Write", file_path="a.py", content="SECRET FILE BODY"),
        _done("1", "Blocked: first load with the Skill tool: x", error=True),
        _use("2", "Bash", command=f"git push https://{TOKEN}@host"),
        _done("2", "COMMAND OUTPUT"),
        json.dumps({"type": "result", "total_cost_usd": 0.25, "num_turns": 3,
                    "usage": {"input_tokens": 10, "output_tokens": 5}, "result": "done"}),
    ):
        tracing.observe("code-t", line)
    tracing.send(_session(), stage_passed=False)

    url, kw = sent[-1]
    assert url == "http://lf.test/api/public/ingestion" and kw["auth"] == ("pk", "sk")
    (trace,) = _batch(sent, "trace-create")
    assert trace["sessionId"] == "work-1" and trace["name"] == "dev-agent implement"
    meta = trace["metadata"]
    assert meta["skillsRequired"] == ["superpowers:test-driven-development"]
    assert meta["skillsMissed"] == meta["skillsRequired"]
    assert meta["rules"] == ["am-secrets"] and meta["gateBlocks"] == 1
    assert meta["repo"] == "am-x" and meta["costUsd"] == 0.25
    spans = _batch(sent, "span-create")
    assert [(s["name"], s["level"]) for s in spans] == [("Write", "ERROR"), ("Bash", "DEFAULT")]
    assert all(s["startTime"] and s["endTime"] for s in spans)
    (usage,) = _batch(sent, "generation-create")
    assert usage["usage"] == {"input": 10, "output": 5}
    scores = {s["name"]: s["value"] for s in _batch(sent, "score-create")}
    assert scores == {"required_skills_loaded": 0, "stage_passed": 0}

    wire = json.dumps(kw["json"])
    assert TOKEN not in wire and "SECRET FILE BODY" not in wire and "COMMAND OUTPUT" not in wire


def test_what_was_collected_is_sent_once(sent):
    tracing.observe("code-t", _use("1", "Read", file_path="a.py"))
    tracing.send(_session(), stage_passed=True)
    tracing.send(_session(), stage_passed=True)
    assert _batch(sent, "span-create") == []


def test_long_values_are_cut(sent):
    tracing.observe("code-t", _use("1", "Bash", command="x" * 5000))
    tracing.send(_session(), stage_passed=None)
    (span,) = _batch(sent, "span-create")
    assert len(span["input"]["command"]) == 500
    assert [s["name"] for s in _batch(sent, "score-create")] == ["required_skills_loaded"]


def test_not_configured_means_nothing_is_sent(sent, monkeypatch):
    monkeypatch.delenv("LANGFUSE_SECRET_KEY")
    tracing.observe("code-t", _use("1", "Read", file_path="a.py"))
    tracing.send(_session(), stage_passed=True)
    assert not sent


def test_langfuse_being_down_never_breaks_the_run(sent, monkeypatch):
    def boom(*a, **kw):
        raise tracing.requests.ConnectionError("down")

    monkeypatch.setattr(tracing.requests, "post", boom)
    tracing.send(_session(), stage_passed=True)


def test_the_cli_never_gets_the_keys_but_worker_jobs_do():
    env = {"LANGFUSE_SECRET_KEY": "s", "LANGFUSE_HOST": "h", "PATH": "p"}
    assert tracing.without_keys(env) == {"PATH": "p"}
    assert "LANGFUSE_HOST" in job_manifest.WORKER_ENV_ALLOWLIST
    assert {"LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"} <= {n for n, _ in job_manifest.SECRET_KEYS}


@pytest.mark.parametrize("leaked", [
    '{"password": "hunter2hunter2"}',
    "Authorization: Bearer abcdefgh12345678",
    "LANGFUSE_SECRET_KEY=zz11zz11zz11",
    "login --password hunter2hunter2 now",
    "curl -u admin:hunter2hunter2 http://h",
    "redis://:hunter2hunter2@host:6379",
    "git clone https://hunter2hunter2@host/r",
    "-----BEGIN RSA PRIVATE KEY-----\nhunter2hunter2\n-----END RSA PRIVATE KEY-----",
    "https://h/blob?sv=1&sig=hunter2hunter2",
    "glpat-hunter2hunter2hunter2",
    "AIzahunter2hunter2hunter2hunter2hunter2",
    "pk-lf-hunter2-hunter2",
])
def test_common_secret_shapes_are_hidden(leaked):
    out = mask(leaked)
    assert "hunter2" not in out and "abcdefgh12345678" not in out and "zz11zz11" not in out


@pytest.mark.parametrize("plain", [
    "pytest tests/features/test_token_refresh.py -q",
    "git push -u origin feature/x",
    "explain the basic functionality of the password reset page",
    "https://host/path?page=2&next=a@b",
])
def test_ordinary_text_is_left_alone(plain):
    assert mask(plain) == plain


@pytest.mark.parametrize("command", [
    "cat > a.env <<'EOF'\nFILE BODY\nEOF",
    "$x = @'\nFILE BODY\n'@",
])
def test_text_written_through_the_shell_is_not_sent(sent, command):
    tracing.observe("code-t", _use("1", "Bash", command=command))
    tracing.send(_session(), stage_passed=None)
    assert "FILE BODY" not in json.dumps(sent[-1][1]["json"])


def _store(status, session_ids):
    state = SimpleNamespace(status=status, session_ids=session_ids)
    return SimpleNamespace(get=lambda _id: SimpleNamespace(stages={"implement": state}))


@pytest.mark.parametrize("status,ids,expected", [
    ("passed", ["code-t"], True),
    ("failed", ["code-t"], False),
    ("running", ["code-t"], None),
    ("failed", ["an-earlier-run"], None),  # this run was never judged
])
def test_only_a_judged_run_gets_a_stage_score(status, ids, expected):
    assert tracing.stage_result(_session(), _store(status, ids)) is expected


def test_a_paused_run_gets_no_stage_score():
    session = _session()
    session.status = "paused"
    assert tracing.stage_result(session, _store("passed", ["code-t"])) is None


@pytest.mark.parametrize("leaked", [
    '{"password": "Xy9,hunter2"}',
    '{"password": "my hunter2"}',
    'password="abc;hunter2"',
    "PASSWORD=ab&hunter2",
    'curl -d "{\\"password\\":\\"hunter2\\"}"',
    "curl -uadmin:hunter2 http://h",
    "curl --user=admin:hunter2 http://h",
    "Authorization: token hunter2hunter2",
    "Connect-Thing -Password hunter2",
])
def test_quoted_and_flag_secrets_are_hidden(leaked):
    assert "hunter2" not in mask(leaked)


@pytest.mark.parametrize("plain", [
    "docker run -u 1000:1000 img",
    "date -u +%H:%M",
    "pytest tests/test_secrets.py::test_loads",
])
def test_more_ordinary_commands_are_left_alone(plain):
    assert mask(plain) == plain


def _command_sent(sent, command):
    tracing.observe("code-t", _use("1", "Bash", command=command))
    tracing.send(_session(), stage_passed=None)
    (span,) = _batch(sent, "span-create")
    return span["input"]["command"]


@pytest.mark.parametrize("command", [
    "echo 'first\nFILE BODY' > a.env",
    "python -c '\nFILE BODY\n'",
    "cat <<<'FILE BODY' > a.env",
])
def test_only_the_first_line_of_a_command_is_sent(sent, command):
    assert "FILE BODY" not in _command_sent(sent, command)


def test_a_shift_is_not_mistaken_for_a_heredoc(sent):
    assert _command_sent(sent, "echo $((1<<n)) && ls") == "echo $((1<<n)) && ls"


def test_a_huge_input_is_masked_quickly(sent):
    start = time.monotonic()
    _command_sent(sent, "password" * 25_000)
    assert time.monotonic() - start < 1.0


@pytest.mark.parametrize("leaked", ['export PASSWORD="ab hunter2', "password='abc;hunter2"])
def test_a_quote_that_never_closes_is_still_hidden(leaked):
    assert "hunter2" not in mask(leaked)


def test_the_trace_holds_the_whole_task_masked_and_the_commits(sent, monkeypatch):
    monkeypatch.setenv("DEV_AGENT_COMMIT", "abc1234")
    session = _session()
    session.task = "do the thing. " * 100 + f"token {TOKEN} END\n\nStage requirements (x)"
    session.base_sha = "f" * 40
    tracing.send(session, stage_passed=None)
    (trace,) = _batch(sent, "trace-create")
    assert len(trace["input"]) > 1000 and trace["input"].endswith("END") and TOKEN not in trace["input"]
    assert trace["metadata"]["devAgentCommit"] == "abc1234"
    assert trace["metadata"]["baseSha"] == "f" * 40


def test_a_very_long_task_is_cut_without_leaking_or_stalling(sent):
    session = _session()
    session.task = "a" * 19_990 + " " + TOKEN + "b" * 100_000
    started = time.time()
    tracing.send(session, stage_passed=None)
    (trace,) = _batch(sent, "trace-create")
    assert len(trace["input"]) <= 20_000 and "ghp_" not in trace["input"]
    assert time.time() - started < 10
