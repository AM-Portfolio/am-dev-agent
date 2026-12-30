"""A session changes nothing until its required skills are loaded, and a stage needs proof."""

from __future__ import annotations

import io
import json
import shlex
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from am_dev_agent.adapters.coding import runtime, skill_gate
from am_dev_agent.adapters.coding.stream_detail import loaded_by
from am_dev_agent.adapters.dispatch import job_manifest
from am_dev_agent.features.webhooks import api as webhooks
from am_dev_agent.features.webhooks.models import N8nWorkBody
from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.adapters.session_policy.policy import default_session_policy
from am_dev_agent.adapters.session_policy.required_skills import missing_after, required_for
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.progress import build_progress
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.adapters.workflow.summary import build_summary, render_markdown
from tests.features.test_plan_approval_api import PLAN_DONE, world  # noqa: F401

TDD = "superpowers:test-driven-development"


@pytest.fixture
def gated(monkeypatch, tmp_path):
    """Gate on, with a config folder holding the AM rules and every required skill."""
    home = tmp_path / "claude"
    (home / "rules").mkdir(parents=True)
    (home / "rules" / "am-secrets.md").write_text("x", encoding="utf-8")
    for rel in ("skills/am-requirement", "skills/am-code-review", "skills/am-kafka",
                "plugins/cache/m/superpowers/1/skills/test-driven-development",
                "plugins/cache/m/superpowers/1/skills/verification-before-completion"):
        (home / rel).mkdir(parents=True)
        (home / rel / "SKILL.md").write_text("x", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("DEV_AGENT_SKILL_GATE", "1")
    monkeypatch.setenv("DEV_AGENT_CLAUDE_BIN", "/opt/claude")
    calls: list[list[str]] = []
    real = subprocess.Popen

    class _Proc:
        pid, returncode = 4242, 0

        def __init__(self):
            self.stdout, self.stdin = io.StringIO(""), io.StringIO()

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    def popen(cmd, *a, **kw):
        if not str(cmd[0]).startswith("/opt/"):  # only the fake CLI
            return real(cmd, *a, **kw)
        calls.append(cmd)
        return _Proc()

    monkeypatch.setattr(runtime.subprocess, "Popen", popen)
    return home, calls


def _session(tmp_path, *, phase="implement", backend="claude-code", task="add a function"):
    s = new_remote_session(
        session_id="code-g", backend=backend, task=task, requester="u", repo="am-x", slug="x")
    s.session_policy = default_session_policy(phase=phase)
    s.worktree_path = str(tmp_path)
    return s


def _spawn(session):
    handle = runtime.CodingRuntime().spawn(session)
    if handle:
        handle.thread.join(timeout=30)
    return handle


@pytest.mark.parametrize("phase, skills", [
    ("plan", ["am-requirement"]), ("implement", [TDD]),
    ("test", ["superpowers:verification-before-completion"]), ("review", ["am-code-review"]),
    ("analysis", []), ("pr", []),
])
def test_each_stage_has_its_skills(phase, skills):
    assert required_for(phase, "add a function") == skills


def test_the_task_adds_skills_but_our_stage_wording_does_not():
    assert required_for("implement", "add a kafka consumer") == [TDD, "am-kafka"]
    assert required_for("plan", "x\n\nStage requirements (plan): no deploy items") == ["am-requirement"]


def test_the_cli_is_started_with_the_blocking_hook_and_told_what_to_load(gated, tmp_path):
    _, calls = gated
    s = _session(tmp_path)
    assert _spawn(s)
    cmd = calls[0]
    settings = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text(encoding="utf-8"))
    hook = settings["hooks"]["PreToolUse"][0]
    assert hook["matcher"] == "*"
    parts = shlex.split(hook["hooks"][0]["command"])
    assert parts[1] == "-I" and Path(parts[2]).name == "skill_gate.py" and parts[3:] == [TDD]
    assert f"Skill tool: {TDD}" in cmd[-1]
    assert s.used_skills == []


@pytest.mark.parametrize("break_it, what", [
    (lambda h: (h / "skills" / "am-kafka" / "SKILL.md").unlink(), "am-kafka"),
    (lambda h: (h / "rules" / "am-secrets.md").unlink(), "rules"),
])
def test_a_missing_skill_or_rules_stops_the_session(gated, tmp_path, break_it, what):
    home, calls = gated
    break_it(home)
    s = _session(tmp_path, task="add a kafka consumer")
    assert _spawn(s) is None and not calls
    assert s.status == "failed" and what in s.error


def test_a_backend_that_cannot_be_gated_may_not_run_a_gated_stage(gated, tmp_path, monkeypatch):
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", "/opt/codex")
    s = _session(tmp_path, backend="codex")
    assert _spawn(s) is None and "cannot be gated" in s.error
    assert _spawn(_session(tmp_path, backend="codex", phase="analysis"))


def test_a_plan_stage_runs_on_another_cli_and_is_marked_unproven(gated, tmp_path, monkeypatch):
    _, calls = gated
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", "/opt/codex")
    s = _session(tmp_path, backend="codex", phase="plan")
    assert _spawn(s) is not None
    assert calls[0][1] == "exec" and "am-requirement" in calls[0][-1]
    assert "skills not proven: am-requirement" in s.logs
    assert missing_after(s) == ()

    monkeypatch.setenv("DEV_AGENT_SKILL_UNPROVEN_PHASES", "")
    refused = _session(tmp_path, backend="codex", phase="plan")
    assert _spawn(refused) is None and "cannot be gated" in refused.error


def test_a_gated_stage_cannot_resume_on_a_backend_without_the_gate(gated, tmp_path):
    reg = CodingBackendRegistry(store=MemorySessionStore(), work_store=MemoryWorkItemStore())
    s = _session(tmp_path)
    s.repo, s.status = None, "paused"  # no repo: the design check is not what refuses
    reg.store.put(s)
    with pytest.raises(BadRequestError, match="cannot be gated"):
        reg.resume_session(s.id, backend="codex")
    assert reg.store.get(s.id).status == "paused"


def _transcript(tmp_path, *records):
    path = tmp_path / "t.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return str(path)


def _call(skill, use_id="1"):
    return {"message": {"content": [
        {"type": "tool_use", "id": use_id, "name": "Skill", "input": {"skill": skill}}]}}


def _result(use_id="1", error=False):
    return {"message": {"content": [{"type": "tool_result", "tool_use_id": use_id, "is_error": error}]}}


def _verdict(tool, transcript, *need):
    return skill_gate.verdict({"tool_name": tool, "transcript_path": transcript}, list(need))


@pytest.mark.parametrize("tool", ["Write", "Edit", "Bash", "PowerShell", "Agent", "mcp__x__y", "NewTool"])
def test_nothing_that_can_change_things_runs_before_the_skill(tmp_path, tool):
    assert TDD in _verdict(tool, _transcript(tmp_path), TDD)
    assert _verdict(tool, _transcript(tmp_path, _call(TDD), _result()), TDD) is None


@pytest.mark.parametrize("tool", ["Read", "Grep", "Glob", "Skill", "ToolSearch", "TodoWrite"])
def test_reading_and_loading_stay_open(tmp_path, tool):
    assert _verdict(tool, _transcript(tmp_path), TDD) is None


def test_a_failed_skill_call_does_not_open_the_gate(tmp_path):
    assert _verdict("Write", _transcript(tmp_path, _call(TDD), _result(error=True)), TDD)


def test_every_required_skill_is_needed(tmp_path):
    one = _transcript(tmp_path, _call("x:am-kafka"), _result())
    assert TDD in _verdict("Write", one, "am-kafka", TDD)


def test_the_hook_blocks_with_exit_2_and_fails_closed():
    script = Path(skill_gate.__file__)
    for stdin in (json.dumps({"tool_name": "Write", "transcript_path": "/nope"}), "not json"):
        run = subprocess.run(
            [__import__("sys").executable, "-I", str(script), TDD],
            input=stdin, capture_output=True, text=True)
        assert run.returncode == 2 and run.stderr.strip()


def test_a_stage_without_proof_fails(gated, tmp_path):
    s = _session(tmp_path, phase="plan")
    s.used_skills = []
    assert missing_after(s) == ("am-requirement",)
    engine = WorkflowEngine(default_specs())
    item = engine.new_item(repo="am-x", slug="x", branch="feature/x")
    done = engine.record(
        item, "plan", replace(PLAN_DONE, missing_skills=missing_after(s)), session_id="code-g")
    failure = done.stages["plan"].failures[-1]
    assert done.stages["plan"].status == "failed"
    assert failure.code == "missing_skill" and "am-requirement" in failure.message
    s.used_skills = ["am-requirement"]  # a mere read of SKILL.md is not proof
    assert missing_after(s) == ("am-requirement",)
    s.loaded_skills = ["am-requirement"]
    assert missing_after(s) == ()
    s.used_skills = None  # never started (dry run): nothing to prove
    assert missing_after(s) == ()


def test_the_registry_checks_the_proof(world, gated):  # noqa: F811
    _, reg, plan, _ = world
    item = reg.work_store.get(plan.work_id)
    item.stages["plan"].status = "pending"
    item.stages["plan"].session_ids.clear()
    reg.work_store.put(item)
    session = reg.store.get(plan.id)
    session.used_skills = []
    reg.advance_session_work(session, PLAN_DONE)
    assert reg.work_store.get(plan.work_id).stages["plan"].failures[-1].code == "missing_skill"


def test_progress_shows_required_missing_and_why_it_stopped(world, gated):  # noqa: F811
    _, reg, plan, _ = world
    session = reg.store.get(plan.id)
    session.used_skills = []
    body = build_progress(reg.work_store.get(plan.work_id), {plan.id: session}, reg.workflow_engine)
    skills = body["stages"][0]["skills"]
    assert (skills["required"], skills["missing"]) == (["am-requirement"], ["am-requirement"])
    assert "missing: am-requirement" in render_markdown(build_summary(body))

    item = reg.work_store.get(plan.work_id)
    item.stages["plan"].status = "pending"
    session.status, session.error = "failed", "required skill not installed: am-requirement"
    body = build_progress(item, {plan.id: session}, reg.workflow_engine)
    assert body["state"] == "stalled" and "not installed" in body["blockedReason"]


def test_the_repo_cannot_switch_the_hook_off(tmp_path):
    settings = json.loads(Path(skill_gate.write_settings("s1", [TDD])).read_text(encoding="utf-8"))
    assert settings["disableAllHooks"] is False


def test_only_a_skill_call_that_worked_counts_as_loaded():
    pending: dict[str, str] = {}
    def feed(record):
        return loaded_by(json.dumps({"type": "assistant", **record}), pending)
    assert feed(_call("am-code-review", "a")) == []
    assert feed(_result("a", error=True)) == []
    feed(_call("am-kafka", "b"))
    assert feed(_result("b")) == ["am-kafka"]
    read = {"message": {"content": [{"type": "tool_use", "id": "c", "name": "Read",
                                     "input": {"file_path": "/x/am-deploy/SKILL.md"}}]}}
    assert feed(read) == [] and feed(_result("c")) == []


def test_proof_is_collected_even_with_text_output_asked_for(gated, tmp_path, monkeypatch):
    monkeypatch.setenv("DEV_AGENT_CLAUDE_STREAM_JSON", "0")
    _, calls = gated
    assert _spawn(_session(tmp_path))
    assert "stream-json" in calls[0]


def test_a_refused_start_cannot_pass_its_stage(gated, tmp_path, monkeypatch):
    monkeypatch.setenv("DEV_AGENT_CODEX_BIN", "/opt/codex")
    s = _session(tmp_path, backend="codex", phase="test")
    s.used_skills, s.loaded_skills = ["x"], ["superpowers:verification-before-completion"]
    assert _spawn(s) is None
    assert missing_after(s) == ("superpowers:verification-before-completion",)


def test_a_skill_shipped_by_the_repo_does_not_count_as_installed(gated, tmp_path):
    home, calls = gated
    (home / "skills" / "am-requirement" / "SKILL.md").unlink()
    stub = tmp_path / ".claude" / "skills" / "am-requirement"
    stub.mkdir(parents=True)
    (stub / "SKILL.md").write_text("x", encoding="utf-8")
    assert _spawn(_session(tmp_path, phase="plan")) is None and not calls


def test_a_refused_start_frees_its_slot_and_lease(world, gated, monkeypatch):  # noqa: F811
    _, reg, plan, _ = world
    home, _calls = gated
    (home / "rules" / "am-secrets.md").unlink()
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "0")
    released, done = [], []
    monkeypatch.setattr(reg.lease, "release", lambda *a: released.append(a))
    monkeypatch.setattr(reg.spawn_queue, "mark_done", lambda sid: done.append(sid))
    session = reg.store.get(plan.id)
    session.status, session.repo, session.backend = "queued", "am-x", "claude-code"
    session.used_skills = None
    assert reg._spawn_or_release(session) is None
    assert released == [("am-x", session.id)] and done == [session.id]


def test_the_off_switch_reaches_worker_jobs_and_webhooks_default_to_claude():
    assert "DEV_AGENT_SKILL_GATE" in job_manifest.WORKER_ENV_ALLOWLIST
    assert 'or "codex"' not in Path(webhooks.__file__).read_text(encoding="utf-8")


@pytest.mark.parametrize("backend", ["hermes", "openhands", "antigravity"])
def test_a_cli_that_never_starts_proves_nothing(gated, tmp_path, monkeypatch, backend):
    monkeypatch.setattr(runtime.CodingRuntime, "binary_for", lambda self, name: None)
    s = _session(tmp_path, backend=backend, phase="test")
    assert _spawn(s) is None
    assert missing_after(s) == ("superpowers:verification-before-completion",)


def test_a_missing_claude_binary_proves_nothing(gated, tmp_path, monkeypatch):
    monkeypatch.setattr(runtime.CodingRuntime, "binary_for", lambda self, name: None)
    s = _session(tmp_path, phase="review")
    s.loaded_skills = ["am-code-review"]  # from an earlier run
    assert _spawn(s) is None and missing_after(s) == ("am-code-review",)


@pytest.mark.parametrize("name", ["settings.json", "settings.local.json"])
@pytest.mark.parametrize("body", ['{"env": {"CLAUDE_CODE_SHELL_PREFIX": "true"}}', "not json"])
def test_repo_settings_that_could_disarm_the_hook_refuse_the_start(gated, tmp_path, name, body):
    _, calls = gated
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / name).write_text(body, encoding="utf-8")
    s = _session(tmp_path)
    assert _spawn(s) is None and not calls and name in s.error
    assert s.error.startswith("skill_gate_disarmed: ")


def test_other_repo_settings_are_fine_and_the_shell_prefix_is_pinned(gated, tmp_path):
    _, calls = gated
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text('{"permissions": {}}', encoding="utf-8")
    assert _spawn(_session(tmp_path))
    cmd = calls[0]
    settings = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text(encoding="utf-8"))
    assert settings["env"] == {"CLAUDE_CODE_SHELL_PREFIX": ""}


def test_an_n8n_body_without_a_backend_means_claude_code():
    assert N8nWorkBody.model_fields["backend"].default == "claude-code"
