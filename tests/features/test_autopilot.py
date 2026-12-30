"""Autopilot takes the recommended option, logs it, and still stops where it matters."""

from __future__ import annotations

import time

import pytest

from am_dev_agent.adapters.coding.ask_bridge import parse_ask_payload
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.session_policy.policy import PendingPrompt, default_session_policy, resolve_ask
from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.work_store.codec import work_item_from_dict, work_item_to_dict
from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.stages import default_specs
from tests.contracts.session_fixtures import make_session


def _policy(autonomy: str = "autonomous", phase: str = "implement"):
    return default_session_policy(autonomy=autonomy, phase=phase)


def _ask(policy, question="Which?", options=("a", "b"), recommended="b", phase="implement"):
    return resolve_ask(policy, phase=phase, options=list(options), recommended=recommended, question=question)


def test_autopilot_takes_the_recommendation() -> None:
    assert (_ask(_policy()).wait, _ask(_policy()).choice) == (False, "b")


@pytest.mark.parametrize("autonomy", ["recommend", "ask_always"])
def test_without_autopilot_every_question_waits(autonomy) -> None:
    assert _ask(_policy(autonomy)).wait is True


@pytest.mark.parametrize("phase", ["plan", "review", "pr"])
def test_autopilot_stops_at_approval_stages_and_pr(phase) -> None:
    assert _ask(_policy(phase=phase), phase=phase).wait is True


@pytest.mark.parametrize("question,options", [
    ("Delete the old keys?", ["yes", "no"]),
    ("Which next?", ["force push", "open a PR"]),
    ("Which database?", ["preprod", "local"]),
    ("Drop the table first?", ["yes", "no"]),
    ("Where?", ["production", "laptop"]),
])
def test_autopilot_stops_on_destructive_or_shared_environments(question, options) -> None:
    assert _ask(_policy(), question=question, options=options, recommended=options[0]).wait is True


def test_autopilot_waits_when_nothing_is_recommended() -> None:
    assert _ask(_policy(), recommended="").wait is True


def _registry() -> CodingBackendRegistry:
    return CodingBackendRegistry(store=MemorySessionStore(), work_store=MemoryWorkItemStore())


def _running(reg, autonomy: str, sid: str = "code-d1") -> str:
    s = make_session(sid, status="running")
    s.session_policy.autonomy = autonomy
    s.session_policy.phase = "implement"
    reg.store.put(s)
    return sid


def test_automatic_pick_is_recorded_with_its_reason() -> None:
    reg = _registry()
    sid = _running(reg, "autonomous")
    reg.submit_ask(sid, question="q?", options=["x", "y"], recommended="y", phase="implement", reason="smaller diff")
    [d] = reg.store.get(sid).decisions
    assert (d["question"], d["options"], d["pick"], d["reason"], d["how"], d["stage"]) == (
        "q?", ["x", "y"], "y", "smaller diff", "autopilot", "implement")
    assert d["suggestedBy"] and d["at"]


def test_human_answer_is_recorded_once() -> None:
    reg = _registry()
    sid = _running(reg, "recommend")
    reg.submit_ask(sid, question="q?", options=["x", "y"], recommended="y", phase="implement", reason="r")
    assert reg.store.get(sid).decisions == []
    reg.answer(sid, choice="x")
    with pytest.raises(Exception):
        reg.answer(sid, choice="x")
    [d] = reg.store.get(sid).decisions
    assert (d["pick"], d["how"], d["reason"]) == ("x", "human", "r")


def test_timeout_never_answers_a_waiting_question() -> None:
    reg = _registry()
    sid = "code-t1"
    s = make_session(sid, status="waiting_for_user")
    s.pending_prompt = PendingPrompt(question="q?", options=["a", "b"], recommended="b",
                                     phase="review", asked_at=time.time() - 10_000, timeout_sec=600)
    reg.store.put(s)
    got = reg.get_session(sid)
    assert got.status == "waiting_for_user" and got.last_answer is None


def test_decisions_and_autopilot_survive_storage() -> None:
    s = make_session("code-s1", status="running")
    s.decisions = [{"pick": "a"}]
    assert session_from_dict(session_to_dict(s)).decisions == [{"pick": "a"}]
    item = WorkflowEngine(default_specs()).new_item(repo="am-x", slug="s", branch="feature/s")
    data = work_item_to_dict(item)
    assert work_item_from_dict({**data, "autopilot": True}).autopilot is True
    data.pop("autopilot")
    assert work_item_from_dict(data).autopilot is False


def test_cli_ask_line_carries_the_reason() -> None:
    line = 'DEV_AGENT_ASK: {"question":"q","options":["a"],"reason":"because"}'
    assert parse_ask_payload(line)["reason"] == "because"


def test_decisions_show_in_progress_summary_and_trace() -> None:
    from am_dev_agent.adapters.coding import tracing
    from am_dev_agent.adapters.workflow.progress import build_progress
    from am_dev_agent.adapters.workflow.summary import build_summary, render_markdown

    item = WorkflowEngine(default_specs()).new_item(repo="am-x", slug="s", branch="feature/s")
    s = make_session("code-p1", status="running")
    s.work_id, s.session_policy.phase = item.id, "implement"
    s.decisions = [{"stage": "implement", "question": "Which?", "pick": "patch", "how": "autopilot",
                    "reason": "smaller", "options": ["patch", "rewrite"], "suggestedBy": "codex", "at": 1.0}]
    progress = build_progress(item, {s.id: s}, WorkflowEngine(default_specs()))
    assert progress["decisions"] == s.decisions and progress["autopilot"] is False
    text = render_markdown(build_summary(progress))
    assert "Which?" in text and "patch" in text and "autopilot" in text
    trace = tracing._batch(s, {"steps": {}, "result": {}, "blocks": 0}, None)[0]["body"]
    assert trace["metadata"]["decisions"][0]["pick"] == "patch"


def test_ask_endpoint_body_accepts_a_reason() -> None:
    from am_dev_agent.features.sessions.models import SubmitAskBody

    assert SubmitAskBody(question="q", options=["a"], reason="why").reason == "why"


@pytest.mark.parametrize("autonomy,phase,told", [
    ("autonomous", "analysis", True),
    ("autonomous", "plan", False),  # a question there would park the run for good
    ("recommend", "analysis", False),
])
def test_agent_is_told_how_to_raise_a_choice_only_when_autopilot_can_answer(monkeypatch, autonomy, phase, told) -> None:
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    s = _registry().start_session(backend="claude-code", task="look into x", requester="t",
                                  phase=phase, autonomy=autonomy, priority=50)
    assert ("DEV_AGENT_ASK" in s.context_seed) is told


def test_a_paused_question_is_answered_by_resuming(monkeypatch) -> None:
    from am_dev_agent.adapters.coding.checkpoint import build_handoff

    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    reg = _registry()
    s = make_session("code-p1", status="paused")
    s.pause_reason = "awaiting_answer"
    s.pending_prompt = PendingPrompt(question="Delete it?", options=["y", "n"], recommended="y",
                                     phase="implement", timeout_sec=600)
    reg.store.put(s)
    with pytest.raises(Exception, match="answer"):
        reg.resume_session("code-p1")
    got = reg.answer("code-p1", choice="n")
    assert got.status == "queued" and got.pending_prompt is None
    assert "Delete it?" in build_handoff(got, None) and "-> n" in build_handoff(got, None)


def test_a_live_remote_run_cannot_be_answered_yet(monkeypatch) -> None:
    monkeypatch.setenv("DEV_AGENT_EXECUTION", "remote")
    reg = _registry()
    sid = _running(reg, "recommend", "code-l1")
    reg.submit_ask(sid, question="q?", options=["x", "y"], recommended="y", phase="implement")
    with pytest.raises(Exception, match="still finishing"):
        reg.answer(sid, choice="x")


def test_a_stage_cannot_talk_its_way_past_a_stop() -> None:
    reg = _registry()
    sid = _running(reg, "autonomous", "code-pr")
    s = reg.store.get(sid)
    s.session_policy.phase = "pr"
    reg.store.put(s)
    got = reg.submit_ask(sid, question="q?", options=["x", "y"], recommended="y", phase="implement")
    assert got.status == "waiting_for_user" and got.session_policy.phase == "pr"


@pytest.mark.parametrize("word", ["truncate", "purge", "overwrite", "merge", "deploy"])
def test_more_risky_words_stop_autopilot(word) -> None:
    assert _ask(_policy(), question=f"{word} it?", options=["yes", "no"], recommended="yes").wait is True
