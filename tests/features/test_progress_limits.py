"""What review found: hangs, dropped events, heavy reads, leaks into PR text."""

from __future__ import annotations

import json
import os
import subprocess
import threading

import pytest

from am_dev_agent.adapters.coding.stream_detail import diff_stats, parse_work_summary
from am_dev_agent.adapters.event_log.clip import MAX_EVENT_BYTES, clip_event
from am_dev_agent.adapters.workflow.evidence import parse_todos
from am_dev_agent.adapters.workflow.progress import build_progress
from am_dev_agent.adapters.workflow.summary import render_markdown, with_summary
from tests.features.test_plan_approval_api import _auth, world  # noqa: F401
from tests.features.test_work_stream import _events, _run


@pytest.mark.parametrize("event", [
    {"type": "todo", "items": [{"text": "x" * 80, "done": False}] * 2000},
    {"type": "t", "items": list(range(40000))},
    {"type": "t", "a": "y" * 70000, "items": [1] * 40000},
])
def test_an_oversized_event_is_clipped_and_clipping_ends(event):
    out: list = []
    worker = threading.Thread(target=lambda: out.append(clip_event(event)), daemon=True)
    worker.start()
    worker.join(timeout=20)
    assert out, "clip_event did not return"
    assert len(json.dumps(out[0]).encode()) <= MAX_EVENT_BYTES
    assert out[0]["truncated"] is True and set(event) <= set(out[0])


def test_task_ticks_are_capped(tmp_path):
    (tmp_path / "docs" / "s").mkdir(parents=True)
    (tmp_path / "docs" / "s" / "TODO.md").write_text("- [ ] " + "z" * 900 + "\n" + "- [ ] a\n" * 400, encoding="utf-8")
    todos = parse_todos(tmp_path, "s")
    assert len(todos) == 200 and max(len(t) for t, _ in todos) == 300


def test_rework_on_an_earlier_stage_is_still_streamed():
    """Review asks for changes: the new implement session sorts before the review one."""
    def snap(state, implement, timeline):
        return {
            "state": state, "currentStage": "implement", "timeline": timeline,
            "stages": [{"name": "implement", "sessionIds": implement},
                       {"name": "review", "sessionIds": ["r1"]}],
        }

    events = {"i1": [{"n": 1}], "r1": [{"n": 2}], "i2": [{"n": 3}]}
    frames, _ = _run(
        [snap("running", ["i1"], ["i1", "r1"]), snap("running", ["i1", "i2"], ["i1", "r1", "i2"])],
        events, cursor="i1:0")
    assert [e[2] for e in _events(frames)] == [1, 2, 3]


def test_progress_lists_sessions_in_the_order_they_ran(world):  # noqa: F811
    _, reg, plan, _ = world
    early, late = reg.store.get(plan.id), reg.store.get(plan.id)
    item = reg.work_store.get(plan.work_id)
    body = build_progress(item, {plan.id: early}, reg.workflow_engine)
    assert body["timeline"] == [plan.id] and late is not None


@pytest.mark.parametrize("status", ["unavailable", "checks_failed"])
def test_a_session_that_cannot_go_on_is_stalled(world, status):  # noqa: F811
    client, reg, plan, _ = world
    client.post(f"/api/v1/dev-agent/sessions/{plan.id}/approve", headers=_auth("alice"))
    implement = next(s for s in reg.store.list(limit=20) if s.id != plan.id)
    reg.store.patch(implement.id, {"status": status})
    r = client.get(f"/api/v1/dev-agent/work/{plan.work_id}/progress", headers=_auth("alice"))
    assert r.json()["state"] == "stalled"


def test_task_ticks_are_read_once_not_on_every_poll(world, monkeypatch):  # noqa: F811
    from am_dev_agent.features.sessions import service
    from am_dev_agent.features.work import api

    _, reg, plan, _ = world
    asked: list[int] = []
    monkeypatch.setattr(service, "events", lambda _c, _s, after=0: (
        asked.append(after), [{"type": "stdout"}] * (5 - after))[1])
    cache: dict = {}
    api.read_progress(reg, plan.work_id, cache)
    api.read_progress(reg, plan.work_id, cache)
    assert asked == [0, 5]


@pytest.mark.parametrize("secret", [
    "ghs_" + "a" * 36, "xoxb-1234567890-abcdefgh", "password=hunter2hunter2", "token: abcdef123456"])
def test_more_secret_shapes_are_masked(secret):
    line = json.dumps({"type": "result", "result": f"used {secret} here"})
    assert secret not in parse_work_summary(line)


def test_ordinary_words_are_not_masked():
    text = "Fixed task-lifecycle-handling in the risk-assessment module"
    assert parse_work_summary(json.dumps({"type": "result", "result": text})) == text


def test_a_lost_end_marker_never_costs_a_persons_notes():
    broken = "<!-- dev-agent-summary -->\nold table\nMY NOTES"
    body = with_summary(with_summary(broken, "first"), "second")
    assert "MY NOTES" in body and "second" in body and "first" not in body


def test_agent_text_cannot_close_the_block_or_mention_people():
    summary = {"slug": "s", "size": "S", "files": 0, "added": 0, "removed": 0, "changedFiles": [],
               "stages": [{"name": "plan", "status": "passed", "skills": None, "changes": {"files": []},
                           "summary": "<!-- /dev-agent-summary --> ping @someone"}]}
    text = render_markdown(summary)
    assert "<!--" not in text and "@someone" not in text


def test_counting_lines_never_raises_and_skips_huge_files(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    env = {**os.environ}
    subprocess.run(["git", "-C", str(tmp_path), "-c", "core.hooksPath=", "-c", "user.email=t@t",
                    "-c", "user.name=t", "commit", "-qm", "b", "--allow-empty"], check=True)
    (tmp_path / "huge.txt").write_bytes(b"x\n" * 3_000_000)
    assert diff_stats(tmp_path, "HEAD", env)["files"] == [
        {"path": "huge.txt", "added": 0, "removed": 0}]
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(MemoryError()))
    assert diff_stats(tmp_path, "HEAD", env) == {}


@pytest.mark.parametrize("char", ["z", "\u0938"])
def test_a_long_task_list_stays_a_list_in_its_event(tmp_path, char):
    (tmp_path / "docs" / "s").mkdir(parents=True)
    (tmp_path / "docs" / "s" / "TODO.md").write_text(("- [ ] " + char * 300 + "\n") * 200, encoding="utf-8")
    items = [{"text": t, "done": d} for t, d in parse_todos(tmp_path, "s")]
    event = clip_event({"type": "todo", "items": items})
    assert items and isinstance(event["items"], list) and "truncated" not in event
