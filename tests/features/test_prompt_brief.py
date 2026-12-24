"""Skill instructions and the output contract must be in the prompt the CLI reads."""

from __future__ import annotations

import io

import pytest

from am_dev_agent.adapters.coding import runtime
from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.session_policy.output_contract import contract_text, parse_result_payload
from am_dev_agent.adapters.session_policy.policy import default_session_policy
from am_dev_agent.adapters.session_policy.skill_router import suggest_skills
from am_dev_agent.adapters.workflow.service import build_stage_task

TASK = "add an add function"


@pytest.fixture
def sent(monkeypatch, tmp_path):
    """Spawn without a real CLI; returns a function giving the text the CLI was sent."""
    monkeypatch.setenv("DEV_AGENT_CLAUDE_BIN", "/opt/claude")
    calls: list[list[str]] = []

    class _Proc:
        pid, returncode = 4242, 0

        def __init__(self, cmd, **_kw):
            calls.append(cmd)
            self.stdout = io.StringIO("")

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(runtime.subprocess, "Popen", _Proc)

    def spawn(*, phase="plan", seed=None, **kwargs):
        s = new_remote_session(
            session_id="code-b", backend="claude-code", task=TASK, requester="u", repo="am-x", slug="x"
        )
        s.session_policy = default_session_policy(phase=phase)
        s.context_seed, s.worktree_path = seed, str(tmp_path)
        runtime.CodingRuntime().spawn(s, **kwargs)
        return calls[-1][-1]

    return spawn


def test_prepared_context_is_sent_before_the_task(sent):
    text = sent(seed="SEEDED: follow am-requirement")
    assert text.index("SEEDED: follow am-requirement") < text.rindex(TASK)


@pytest.mark.parametrize("phase, skill", [("plan", "am-requirement"), ("review", "am-code-review")])
def test_a_session_with_no_prepared_context_still_gets_the_skills(sent, phase, skill):
    """Stages launched by the worker and CI sessions are never seeded."""
    text = sent(phase=phase)
    assert "Read and follow their instructions" in text
    assert f"- {skill}" in text
    assert "DEV_AGENT_RESULT" in text
    assert text.rindex(TASK) > text.index(f"- {skill}")


def test_a_native_resume_sends_only_the_new_prompt(sent):
    assert sent(seed="SEEDED", prompt="carry on", resume_id="abc") == "carry on"


def test_our_own_stage_wording_does_not_add_skills():
    """ "no review, deploy or report items" must not load the review and deploy skills."""
    task = build_stage_task("plan", "x", original_task=TASK)
    assert suggest_skills(task, phase="plan").suggested_skills == suggest_skills(
        f"plan for x: {TASK}", phase="plan"
    ).suggested_skills


@pytest.mark.parametrize("phase", ["plan", "review"])
def test_a_long_context_cannot_push_out_the_output_contract(sent, phase):
    seed = "cached research\n" * 1000 + contract_text(phase, slug="x", worktree_path=None)
    text = sent(phase=phase, seed=seed)
    assert "Finish with exactly one line:\nDEV_AGENT_RESULT:" in text


def test_the_review_example_reply_can_be_parsed():
    line = contract_text("review", slug="x", worktree_path=None).strip().splitlines()[-1]
    assert parse_result_payload(line)["review"]["verdict"]


@pytest.mark.parametrize("phase, skill", [("plan", "am-requirement"), ("review", "am-code-review")])
def test_a_very_long_task_does_not_lose_the_skills(sent, phase, skill):
    """The seed puts the task first, so a cut can remove everything after it."""
    text = sent(phase=phase, seed="task: " + "y" * 16000 + "\n## Skill routing (mandatory)\n")
    assert f"- {skill}" in text and "DEV_AGENT_RESULT" in text
