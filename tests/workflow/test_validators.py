"""Default stage validators: fixed Evidence in, failure codes out (pure, no I/O)."""

from __future__ import annotations

from dataclasses import replace

from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import Evidence
from am_dev_agent.adapters.workflow.stages import STAGES, default_specs
from am_dev_agent.adapters.workflow.validators import (
    validate_implement,
    validate_plan,
    validate_pr,
    validate_review,
    validate_test,
)

GOOD = Evidence(
    commits_ahead=2,
    changed_files=("docs/s/PLAN.md",),
    todo_open=(),
    plan_result={"plan": {"todo": [{"text": "do x", "done": False}]}},
    review_result={"review": {"verdict": "approve", "findings": [{"severity": "Minor"}]}},
    check_exit=0,
    check_configured=True,
    pr_url="https://example.invalid/pr/1",
)


def codes(failures):
    return [f.code for f in failures]


def test_good_evidence_passes_every_validator():
    for check in (validate_plan, validate_implement, validate_test, validate_review, validate_pr):
        assert check(GOOD) == []


def test_plan_fails_without_plan_file():
    assert codes(validate_plan(replace(GOOD, plan_result=None))) == ["no_plan_file"]


def test_plan_fails_without_todo():
    assert codes(validate_plan(replace(GOOD, plan_result={"plan": {"todo": []}}))) == ["no_todo"]
    # The inner plan dict (not wrapped in the envelope) is accepted too.
    assert codes(validate_plan(replace(GOOD, plan_result={"todo": []}))) == ["no_todo"]
    assert validate_plan(replace(GOOD, plan_result={"todo": [{"text": "t"}]})) == []


def test_implement_fails_with_no_commits_even_if_files_listed():
    ev = replace(GOOD, commits_ahead=0, changed_files=("a.py", "b.py"))
    assert codes(validate_implement(ev)) == ["no_commits"]


def test_implement_fails_with_no_changes():
    assert codes(validate_implement(replace(GOOD, changed_files=()))) == ["no_changes"]


def test_implement_fails_with_open_todo():
    ev = replace(GOOD, todo_open=("write docs",))
    assert codes(validate_implement(ev)) == ["todo_open"]
    all_bad = replace(GOOD, commits_ahead=0, changed_files=(), todo_open=("x",))
    assert codes(validate_implement(all_bad)) == ["no_commits", "no_changes", "todo_open"]


def test_test_stage_auto_skips_without_check_command():
    engine = WorkflowEngine(default_specs(), now=lambda: 5.0)
    item = engine.new_item(repo="am-x", slug="s", branch="b")
    item = engine.record(item, "plan", GOOD, session_id="s1")
    item = engine.record(item, "implement", GOOD, session_id="s2")
    ev = replace(GOOD, check_configured=False, check_exit=None)
    assert validate_test(ev) == []
    item = engine.record(item, "test", ev, session_id="s3")
    st = item.stages["test"]
    assert st.status == "skipped"
    assert st.skip_reason == "no check command configured"
    assert st.skipped_by == "system"
    assert st.attempts == 0
    assert engine.next_action(item).stage == "review"


def test_test_stage_fails_on_nonzero_or_missing_exit():
    assert codes(validate_test(replace(GOOD, check_exit=1))) == ["check_failed"]
    assert codes(validate_test(replace(GOOD, check_exit=None))) == ["check_failed"]
    assert validate_test(replace(GOOD, check_exit=0)) == []


def test_review_fails_without_review():
    assert codes(validate_review(replace(GOOD, review_result=None))) == ["no_review"]


def test_review_fails_with_blocking_findings():
    blocked = {"review": {"verdict": "request-changes",
                          "findings": [{"severity": "Minor"}, {"severity": "blocker"}]}}
    assert codes(validate_review(replace(GOOD, review_result=blocked))) == ["blocking_findings"]
    inner = {"findings": [{"severity": "Blocker", "summary": "x"}]}
    assert codes(validate_review(replace(GOOD, review_result=inner))) == ["blocking_findings"]


def test_pr_fails_without_url():
    assert codes(validate_pr(replace(GOOD, pr_url=None))) == ["no_pr"]
    assert codes(validate_pr(replace(GOOD, pr_url="  "))) == ["no_pr"]


def test_default_specs_order_and_defaults():
    specs = default_specs()
    assert tuple(s.name for s in specs) == STAGES == ("plan", "implement", "test", "review", "pr", "deploy")
    assert all(s.required and s.max_attempts == 2 for s in specs)


def test_plan_that_touches_code_fails():
    ev = replace(GOOD, changed_files=("docs/s/PLAN.md", "src/a.py"))
    failures = validate_plan(ev)
    assert [f.code for f in failures] == ["code_before_approval"]
    assert "src/a.py" in failures[0].message and "docs/s/PLAN.md" not in failures[0].message


def test_plan_that_only_writes_docs_passes():
    assert validate_plan(replace(GOOD, changed_files=("docs/s/PLAN.md", "docs/s/TODO.md"))) == []
