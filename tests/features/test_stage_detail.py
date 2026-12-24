"""What a stage did: task ticks, skills used, size of the change."""

from __future__ import annotations

import io
import json
import subprocess

import pytest

from am_dev_agent.adapters.coding import runtime
from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.coding.stream_detail import diff_stats, head_sha, parse_skill_uses
from am_dev_agent.adapters.session_policy.policy import default_session_policy
from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict
from am_dev_agent.adapters.workflow.evidence import parse_todos
from am_dev_agent.adapters.workflow.progress import build_progress
from tests.features.test_plan_approval_api import _auth, world  # noqa: F401


def _tool(name, **inputs):
    return json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": name, "input": inputs}]}})


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=", "-c", "user.email=t@t",
         "-c", "user.name=t", *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    return tmp_path


def test_a_skill_call_and_a_skill_file_read_count():
    assert parse_skill_uses(_tool("Skill", skill="am-code-review")) == ["am-code-review"]
    assert parse_skill_uses(_tool("Read", file_path="/h/skills/am-deploy/SKILL.md")) == ["am-deploy"]
    assert parse_skill_uses(_tool("Read", file_path="C:\\h\\skills\\am-kafka\\SKILL.md")) == ["am-kafka"]
    assert parse_skill_uses(_tool("Read", file_path="README.md")) == []
    assert parse_skill_uses("plain text") == []


def test_diff_stats_counts_committed_uncommitted_and_new_files(repo):
    base = head_sha(repo)
    (repo / "a.py").write_text("one\nTWO\nthree\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "change")
    (repo / "new.py").write_text("x\ny\n", encoding="utf-8")
    (repo / "b.bin").write_bytes(b"\x00\x01\x02")
    stats = diff_stats(repo, base)
    assert {f["path"]: (f["added"], f["removed"]) for f in stats["files"]} == {
        "a.py": (2, 1), "new.py": (2, 0), "b.bin": (0, 0)}
    assert (stats["added"], stats["removed"]) == (4, 1)


def test_parse_todos(tmp_path):
    (tmp_path / "docs" / "s").mkdir(parents=True)
    (tmp_path / "docs" / "s" / "TODO.md").write_text("- [x] a\n- [ ] b\nnote\n", encoding="utf-8")
    assert parse_todos(tmp_path, "s") == (("a", True), ("b", False))
    assert parse_todos(tmp_path, "../..") == ()
    assert parse_todos(tmp_path, "missing") == ()


def test_stream_json_is_on_without_file_logging(monkeypatch):
    monkeypatch.setenv("DEV_AGENT_FILE_LOG", "0")
    monkeypatch.delenv("DEV_AGENT_CLAUDE_STREAM_JSON", raising=False)
    assert runtime._stream_json_enabled() is True


def test_a_run_records_skills_ticks_and_change_size(monkeypatch, repo):
    monkeypatch.setenv("DEV_AGENT_CLAUDE_BIN", "/opt/claude")
    todo = repo / "docs" / "x" / "TODO.md"
    todo.parent.mkdir(parents=True)
    todo.write_text("- [ ] a\n", encoding="utf-8")

    def output():
        yield _tool("Skill", skill="am-requirement") + "\n"
        yield _tool("Read", file_path="x") + "\n"  # nothing changed: no second event
        todo.write_text("- [x] a\n", encoding="utf-8")
        (repo / "a.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
        yield _tool("Skill", skill="am-requirement") + "\n"

    class _Proc:
        pid, returncode = 4242, 0
        stdin = io.StringIO()

        def __init__(self, *_a, **_kw):
            self.stdout = output()

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    events: list[dict] = []
    real = subprocess.Popen  # git must still run
    monkeypatch.setattr(runtime.subprocess, "Popen", lambda cmd, *a, **kw: (
        real(cmd, *a, **kw) if cmd[0] == "git" else _Proc()))
    monkeypatch.setattr(runtime, "append_event", lambda _sid, e: events.append(e))
    s = new_remote_session(
        session_id="code-d", backend="claude-code", task="t", requester="u", repo="am-x", slug="x")
    s.session_policy = default_session_policy(phase="implement")
    s.worktree_path = str(repo)
    handle = runtime.CodingRuntime().spawn(s)
    handle.thread.join(timeout=30)

    assert s.used_skills == ["am-requirement"]
    ticks = [e["items"] for e in events if e["type"] == "todo"]
    assert ticks == [[{"text": "a", "done": False}], [{"text": "a", "done": True}]]
    assert {f["path"] for f in s.diff_stats["files"]} >= {"a.py"}
    kept = session_from_dict(session_to_dict(s))
    assert (kept.used_skills, kept.diff_stats) == (s.used_skills, s.diff_stats)


def test_progress_reports_skills_and_changes_per_stage(world):  # noqa: F811
    client, reg, plan, _ = world
    session = reg.store.get(plan.id)
    session.session_policy.suggested_skills = ["am-requirement", "am-kafka"]
    session.used_skills = ["am-requirement"]
    session.diff_stats = {"files": [{"path": "d.md", "added": 3, "removed": 0}],
                          "added": 3, "removed": 0}
    stages = build_progress(
        reg.work_store.get(plan.work_id), {plan.id: session}, reg.workflow_engine)["stages"]
    assert stages[0]["skills"] == {
        "suggested": ["am-requirement", "am-kafka"], "used": ["am-requirement"],
        "notUsed": ["am-kafka"], "required": [], "missing": []}
    assert stages[0]["changes"]["added"] == 3


def test_unrecorded_skills_are_null_not_empty(world):  # noqa: F811
    _, reg, plan, _ = world
    stages = build_progress(
        reg.work_store.get(plan.work_id), {plan.id: reg.store.get(plan.id)},
        reg.workflow_engine)["stages"]
    assert stages[0]["skills"]["used"] is None and stages[0]["skills"]["notUsed"] is None


def test_the_newest_task_ticks_win_over_the_plan(world, monkeypatch):  # noqa: F811
    from am_dev_agent.features.sessions import service

    client, reg, plan, _ = world
    reg.store.patch(plan.id, {"result": {"kind": "plan", "plan": {
        "todo": [{"text": "t", "done": False}]}}})
    client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve", headers=_auth("alice"))
    ticked = [{"text": "t", "done": True}]
    monkeypatch.setattr(service, "events", lambda _c, sid, after=0: (
        [] if sid == plan.id else [{"type": "todo", "items": ticked}]))
    r = client.get(f"/api/v1/dev-agent/work/{plan.work_id}/progress", headers=_auth("alice"))
    assert r.json()["tasks"] == ticked


def test_git_gets_only_the_environment_it_is_given(repo, monkeypatch):
    """The agent controls the worktree's git config: no worker credentials for git."""
    import os

    seen: list = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: (seen.append(kw.get("env")), real(cmd, **kw))[1])
    env = {**os.environ, "MARK": "cli"}
    diff_stats(repo, head_sha(repo, env), env)
    assert seen and all(e is not None and e.get("MARK") == "cli" for e in seen)
