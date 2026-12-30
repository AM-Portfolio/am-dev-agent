"""Regressions for the review of PR 12."""

from __future__ import annotations

import json
import subprocess

import pytest

from am_dev_agent.adapters.coding.stream_detail import diff_stats, mask
from am_dev_agent.adapters.coding.tracing import _command
from am_dev_agent.adapters.coding.write_scope import docs_push_sha
from am_dev_agent.adapters.event_log.clip import clip_event
from am_dev_agent.adapters.session_policy.stops import ASK_INSTRUCTION
from am_dev_agent.adapters.workflow.evidence import parse_todos
from am_dev_agent.adapters.workflow.summary import render_markdown


@pytest.mark.parametrize("text", [
    json.dumps({"password": 'ab"SENTINEL'}),
    'curl --password "alpha SENTINEL" https://x.test',
    "curl -u 'bob:alpha SENTINEL' https://x.test",
    'connect -Password "alpha SENTINEL"',
    "sshpass -p 'alpha SENTINEL' ssh h",
    "curl -H 'Cookie: session=SENTINEL123456' https://x.test",
    "curl --cookie session=SENTINEL123456 https://x.test",
])
def test_the_whole_credential_is_masked(text):
    assert "SENTINEL" not in mask(text)


@pytest.mark.parametrize("text", [
    "printf '%s' 'SENTINEL' > private.txt",
    "echo SENTINEL >> notes",
    "echo SENTINEL | tee out.txt",
])
def test_a_body_written_by_a_command_is_not_sent(text):
    assert "SENTINEL" not in _command(text)


def test_decisions_in_the_summary_are_masked_and_cannot_close_the_block():
    marker = "<!-- /dev-agent-summary -->"
    out = render_markdown({
        "slug": "s", "size": "S", "files": 1, "added": 1, "removed": 0, "stages": [],
        "changedFiles": [{"path": f"docs/{marker}.md", "added": 1, "removed": 0}],
        "decisions": [{"stage": marker, "question": "use password=SENTINEL99?", "pick": "y",
                       "how": "human", "reason": ""}],
    })
    assert "SENTINEL99" not in out and marker not in out


def test_a_clipped_list_stays_a_list():
    event = {"type": "todo", "items": [{"text": '"' * 300, "done": False}] * 150}
    got = clip_event(event)
    assert got["truncated"] and isinstance(got["items"], list) and got["items"]


def test_a_very_large_todo_file_is_read_only_up_to_the_limit(tmp_path, monkeypatch):
    from pathlib import Path

    pack = tmp_path / "docs" / "s"
    pack.mkdir(parents=True)
    (pack / "TODO.md").write_text("- [ ] a\n", encoding="utf-8")
    monkeypatch.setattr(Path, "read_text", lambda *a, **k: pytest.fail("read whole file"))
    assert parse_todos(tmp_path, "s") == (("a", False),)


def test_a_path_with_a_quote_has_its_lines_counted(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("-c", "user.name=t", "-c", "user.email=t@x", "commit", "-q", "--allow-empty", "-m", "i")
    (tmp_path / "it's [ä].txt").write_text("1\n2\n", encoding="utf-8")
    assert diff_stats(tmp_path, git("rev-parse", "HEAD"))["added"] == 2


def test_docs_push_is_refused_when_push_goes_elsewhere():
    def run(args, *, network=False):
        if args[:2] == ["remote", "get-url"]:
            return "https://real/repo\n" if "--push" in args else "/tmp/fake\n"
        if args[0] == "rev-parse":
            return "a" * 40
        if args[0] == "ls-remote":
            return "b" * 40 + "\trefs/heads/x"
        return ""

    assert docs_push_sha(run, "x", "b" * 40) is None


def test_the_ask_instruction_covers_a_risky_question():
    assert "question" in ASK_INSTRUCTION.split("If ")[1]


# ---------------------------------------------------------------- workflow and worker


def _reg(store=None):
    from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
    from am_dev_agent.adapters.session_store.memory import MemorySessionStore
    from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore

    return CodingBackendRegistry(store=store or MemorySessionStore(), work_store=MemoryWorkItemStore())


def test_a_second_answer_to_the_same_question_is_refused(monkeypatch):
    import copy
    import time

    from am_dev_agent.adapters.coding.base import PendingPrompt
    from am_dev_agent.shared.errors import ConflictError
    from tests.features.test_autopilot import make_session

    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    reg = _reg()
    s = make_session("code-2x", status="paused")
    s.pause_reason = "awaiting_answer"
    s.pending_prompt = PendingPrompt(question="q?", options=["a", "b"], recommended="a",
                                     phase="implement", timeout_sec=600, asked_at=time.time())
    reg.store.put(s)
    stale = copy.deepcopy(reg.store.get("code-2x"))
    reg.answer("code-2x", choice="a")
    reg.store.patch("code-2x", {"status": "paused"})  # as it was before the first answer resumed it
    monkeypatch.setattr(reg.store, "get", lambda _sid: stale)
    with pytest.raises(ConflictError):
        reg.answer("code-2x", choice="b")


def test_approval_is_for_the_plan_the_person_read():
    from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
    from am_dev_agent.adapters.workflow import service
    from am_dev_agent.adapters.workflow.engine import WorkflowEngine
    from am_dev_agent.adapters.workflow.model import StageState
    from am_dev_agent.adapters.workflow.stages import default_specs
    from am_dev_agent.shared.errors import BadRequestError

    works = MemoryWorkItemStore()
    item = service.get_or_create_work_item(works, WorkflowEngine(default_specs()), repo="r",
                                           slug="s", branch="feature/s")
    item.stages["plan"] = StageState(status="passed", session_ids=["p2"])
    works.put(item)
    with pytest.raises(BadRequestError, match="replaced"):
        service.approve_plan(item.id, by="human:a", work_store=works, plan_session="p1")


def test_a_test_stage_without_skill_proof_fails_rather_than_skips():
    from am_dev_agent.adapters.workflow.engine import WorkflowEngine
    from am_dev_agent.adapters.workflow.model import Evidence, StageState
    from am_dev_agent.adapters.workflow.stages import default_specs

    engine = WorkflowEngine(default_specs())
    item = engine.new_item(repo="r", slug="s", branch="feature/s")
    for name in ("plan", "implement"):
        item.stages[name] = StageState(status="passed")
    evidence = Evidence(commits_ahead=1, changed_files=(), todo_open=(), plan_result=None,
                        review_result=None, check_exit=None, check_configured=False, pr_url=None,
                        missing_skills=("am-quality-bar",))
    assert engine.record(item, "test", evidence, session_id="t1").stages["test"].status == "failed"


def test_an_env_assignment_before_a_write_is_not_sent():
    assert "SENTINEL" not in _command("PASSWORD=SENTINEL123 echo x > f")
    assert _command("echo hi 2>&1") == "echo hi 2>&1"


def test_the_redis_key_prefix_reaches_the_worker_even_when_it_looks_like_a_key(monkeypatch):
    from am_dev_agent.adapters.dispatch.job_manifest import worker_env

    monkeypatch.setenv("DEV_AGENT_REDIS_KEY_PREFIX", "sk-dev:")
    assert {"name": "DEV_AGENT_REDIS_KEY_PREFIX", "value": "sk-dev:"} in worker_env()


def test_a_slug_typed_with_spaces_finds_its_work_item():
    from am_dev_agent.adapters.workflow import service
    from am_dev_agent.adapters.workflow.model import StageState
    from am_dev_agent.shared.errors import BadRequestError

    reg = _reg()
    item = service.get_or_create_work_item(reg.work_store, reg.workflow_engine, repo="r",
                                           slug="my-feature", branch="feature/my-feature")
    item.stages["plan"] = StageState(status="passed")
    reg.work_store.put(item)
    with pytest.raises(BadRequestError):  # waiting for approval, not a new piece of work
        reg._needs_design(
            reg._existing_work(task="add it", repo="r", slug="My Feature", work_id=None),
            may_write=False,
        )
