"""WorkflowEngine: next_action, record, skip — pure, deterministic (injected clock)."""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest

from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import (
    Blocked,
    Done,
    Evidence,
    Failure,
    Launch,
    StageSpec,
    Wait,
)
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.shared.errors import BadRequestError

GOOD = Evidence(
    commits_ahead=1,
    changed_files=("docs/s/PLAN.md",),
    todo_open=(),
    plan_result={"plan": {"todo": [{"text": "t", "done": False}]}},
    review_result={"review": {"verdict": "approve", "findings": []}},
    check_exit=0,
    check_configured=True,
    pr_url="https://example.invalid/pr/7",
)
NO_COMMITS = replace(GOOD, commits_ahead=0)


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        self.t += 1.0
        return self.t


@pytest.fixture
def engine():
    return WorkflowEngine(default_specs(), now=Clock())


@pytest.fixture
def item(engine):
    return engine.new_item(repo="am-x", slug="feat-a", branch="feature/a")


def pass_through(engine, item, *stages):
    for i, stage in enumerate(stages):
        item = engine.record(item, stage, GOOD, session_id=f"pass-{stage}-{i}")
        if stage == "plan":
            item = engine.approve_plan(item, by="human:test")
    return item


def test_new_item_starts_pending_at_version_zero(engine, item):
    assert item.id.startswith("work-") and item.version == 0
    assert (item.repo, item.slug, item.branch, item.pr_url) == ("am-x", "feat-a", "feature/a", None)
    assert list(item.stages) == ["plan", "implement", "test", "review", "pr", "deploy"]
    assert all(s.status == "pending" and s.attempts == 0 for s in item.stages.values())
    assert item.created_at == item.updated_at == 101.0


def test_next_action_launches_first_unfinished_stage(engine, item):
    assert engine.next_action(item) == Launch(stage="plan", failures=())
    item = pass_through(engine, item, "plan")
    assert engine.next_action(item) == Launch(stage="implement", failures=())


def test_running_stage_waits(engine, item):
    item.stages["plan"].status = "running"
    assert engine.next_action(item) == Wait(stage="plan")


def test_failed_stage_relaunches_with_its_failures(engine, item):
    item = pass_through(engine, item, "plan")
    item = engine.record(item, "implement", NO_COMMITS, session_id="s-impl-1")
    st = item.stages["implement"]
    assert (st.status, st.attempts) == ("failed", 1)
    assert [f.code for f in st.failures] == ["no_commits"]
    action = engine.next_action(item)
    assert isinstance(action, Launch) and action.stage == "implement"
    assert [f.code for f in action.failures] == ["no_commits"]


def test_attempts_exhausted_blocks(engine, item):
    item = pass_through(engine, item, "plan")
    item = engine.record(item, "implement", NO_COMMITS, session_id="s1")
    item = engine.record(item, "implement", NO_COMMITS, session_id="s2")
    assert item.stages["implement"].attempts == 2
    action = engine.next_action(item)
    assert isinstance(action, Blocked) and action.stage == "implement"
    assert "no_commits" in action.reason


def test_blocked_status_blocks(engine, item):
    item.stages["plan"].status = "blocked"
    action = engine.next_action(item)
    assert isinstance(action, Blocked) and action.stage == "plan"


def test_passing_record_after_failure_clears_failures(engine, item):
    item = engine.record(item, "plan", replace(GOOD, plan_result=None), session_id="s1")
    item = engine.record(item, "plan", GOOD, session_id="s2")
    st = item.stages["plan"]
    assert (st.status, st.attempts, st.failures) == ("passed", 1, [])
    assert st.session_ids == ["s1", "s2"]


def test_all_passed_is_done(engine, item):
    item = pass_through(engine, item, "plan", "implement", "test", "review", "pr", "deploy")
    assert engine.next_action(item) == Done()
    assert item.pr_url == "https://example.invalid/pr/7"


def test_record_is_idempotent_for_same_session_id(engine, item):
    item = engine.record(item, "plan", replace(GOOD, plan_result=None), session_id="s1")
    again = engine.record(item, "plan", replace(GOOD, plan_result=None), session_id="s1")
    st = again.stages["plan"]
    assert (st.status, st.attempts, st.session_ids) == ("failed", 1, ["s1"])


def test_record_does_not_mutate_input(engine, item):
    before = copy.deepcopy(item)
    out = engine.record(item, "plan", replace(GOOD, plan_result=None), session_id="s1")
    assert item == before
    assert out is not item and out.stages["plan"] is not item.stages["plan"]
    before2 = copy.deepcopy(out)
    engine.skip(out, "review", reason="trivial change", by="human:alice")
    assert out == before2


def test_record_on_finished_stage_is_noop(engine, item):
    item = pass_through(engine, item, "plan")
    again = engine.record(item, "plan", replace(GOOD, plan_result=None), session_id="later")
    assert again == item
    assert again.stages["plan"].status == "passed"


def test_record_out_of_order_raises(engine, item):
    with pytest.raises(BadRequestError):
        engine.record(item, "implement", GOOD, session_id="s1")


def test_record_unknown_stage_raises(engine, item):
    with pytest.raises(BadRequestError):
        engine.record(item, "deploy", GOOD, session_id="s1")  # type: ignore[arg-type]


def test_record_stamps_updated_at(engine, item):
    out = engine.record(item, "plan", GOOD, session_id="s1")
    assert out.updated_at > item.updated_at and out.created_at == item.created_at


def test_agent_cannot_skip_required_stage(engine, item):
    with pytest.raises(BadRequestError):
        engine.skip(item, "review", reason="looks fine", by="agent")
    with pytest.raises(BadRequestError):
        engine.skip(item, "review", reason="looks fine", by="humanoid")


def test_human_waiver_of_required_stage_is_recorded_with_reason_and_user(engine, item):
    item = pass_through(engine, item, "plan", "implement", "test")
    out = engine.skip(item, "review", reason="docs-only change", by="human:alice")
    st = out.stages["review"]
    assert (st.status, st.skip_reason, st.skipped_by) == ("skipped", "docs-only change", "human:alice")
    assert engine.next_action(out) == Launch(stage="pr", failures=())
    bare = engine.skip(item, "review", reason="docs-only", by="human")
    assert bare.stages["review"].skipped_by == "human"


def test_skip_without_reason_raises(engine, item):
    for reason in ("", "   "):
        with pytest.raises(BadRequestError):
            engine.skip(item, "review", reason=reason, by="human:alice")


def test_skip_finished_stage_raises(engine, item):
    item = pass_through(engine, item, "plan")
    with pytest.raises(BadRequestError):
        engine.skip(item, "plan", reason="x", by="human:alice")


def test_optional_stage_skip_by_anyone(engine):
    item = engine.new_item(repo="am-x", slug="s", branch="b", optional=frozenset({"review"}))
    assert item.stages["review"].required is False
    out = engine.skip(item, "review", reason="small fix", by="agent")
    assert (out.stages["review"].status, out.stages["review"].skipped_by) == ("skipped", "agent")
    with pytest.raises(BadRequestError):  # plan is still required
        engine.skip(item, "plan", reason="small fix", by="agent")


def test_new_item_rejects_unknown_optional_stage(engine):
    with pytest.raises(BadRequestError):
        engine.new_item(repo="r", slug="s", branch="b", optional=frozenset({"bogus"}))  # type: ignore[arg-type]


def test_engine_with_custom_specs_and_max_attempts():
    def needs_pr(ev: Evidence) -> list[Failure]:
        return [] if ev.pr_url else [Failure("no_pr", "no pr")]

    specs = [
        StageSpec(name="implement", required=True, max_attempts=3, validate=lambda ev: []),
        StageSpec(name="pr", required=False, max_attempts=1, validate=needs_pr),
    ]
    engine = WorkflowEngine(specs, now=Clock())
    item = engine.new_item(repo="r", slug="s", branch="b")
    assert list(item.stages) == ["implement", "pr"]
    assert item.stages["pr"].required is False
    item = engine.record(item, "implement", NO_COMMITS, session_id="s1")  # custom validator passes
    item = engine.record(item, "pr", replace(GOOD, pr_url=None), session_id="s2")
    assert isinstance(engine.next_action(item), Blocked)  # max_attempts=1
    out = engine.skip(item, "pr", reason="no remote", by="agent")  # not required in spec
    assert engine.next_action(out) == Done()


def test_engine_rejects_duplicate_or_empty_specs():
    with pytest.raises(ValueError):
        WorkflowEngine([])
    spec = default_specs()[0]
    with pytest.raises(ValueError):
        WorkflowEngine([spec, spec])


ALL_STAGES = ("plan", "implement", "test", "review", "pr", "deploy")


def test_finishing_the_last_stage_stamps_finished_at_once(engine, item):
    item = pass_through(engine, item, *ALL_STAGES[:-1])
    assert item.finished_at is None
    item = engine.record(item, "deploy", GOOD, session_id="s-deploy")
    assert item.stages["deploy"].status == "skipped"  # no deploy command configured
    assert item.finished_at == item.updated_at
    assert engine.record(item, "deploy", GOOD, session_id="late").finished_at == item.finished_at


def test_skipping_the_last_stage_stamps_finished_at(engine, item):
    item = pass_through(engine, item, *ALL_STAGES[:-1])
    out = engine.skip(item, "deploy", reason="no target", by="human:alice")
    assert out.finished_at == out.updated_at


def test_an_already_finished_item_keeps_an_empty_finished_at(engine, item):
    for st in item.stages.values():
        st.status = "passed"
    assert engine.record(item, "pr", GOOD, session_id="late").finished_at is None


def test_a_stored_finished_at_never_moves(engine, item):
    item = pass_through(engine, item, *ALL_STAGES[:-1])
    out = engine.record(replace(item, finished_at=5.0), "deploy", GOOD, session_id="s-deploy")
    assert out.finished_at == 5.0


def test_first_pr_url_stamps_pr_opened_at_once(engine, item):
    item = engine.record(item, "plan", replace(GOOD, pr_url=None), session_id="s1")
    assert item.pr_opened_at is None
    item = engine.approve_plan(item, by="human:test")
    item = engine.record(item, "implement", GOOD, session_id="s2")
    first = item.pr_opened_at
    assert first is not None
    assert engine.record(item, "test", GOOD, session_id="s3").pr_opened_at == first


def test_a_pr_the_item_already_had_is_not_dated_now(engine, item):
    old = replace(item, pr_url="u")  # opened before dates were recorded
    assert engine.record(old, "plan", GOOD, session_id="s1").pr_opened_at is None


CLI_FAILED = replace(
    GOOD,
    plan_result={"source": "fallback", "status": "failed", "plan": {"todo": [], "files": []}},
)


def test_a_cli_that_failed_to_run_is_not_retried(engine, item):
    # "Not logged in": a second Job would fail the same way, so the stage is blocked after one run
    item = engine.record(item, "plan", CLI_FAILED, session_id="s-plan-1")
    st = item.stages["plan"]
    assert [f.code for f in st.failures] == ["cli_failed"]
    action = engine.next_action(item)
    assert isinstance(action, Blocked) and action.stage == "plan" and "cli_failed" in action.reason


def test_a_plan_without_tasks_is_still_retried_once(engine, item):
    empty = replace(GOOD, plan_result={"plan": {"todo": []}})
    item = engine.record(item, "plan", empty, session_id="s-plan-1")
    assert [f.code for f in item.stages["plan"].failures] == ["no_todo"]
    assert isinstance(engine.next_action(item), Launch)
