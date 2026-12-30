"""The daily rollup: every number's definition, from stored runs and work items."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime

import pytest

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.session_policy.policy import PendingPrompt, default_session_policy
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import Failure, StageState, WorkItem
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.features.metrics.rollup import IST, failure_group, rollup

DAY = date(2026, 12, 24)


def ts(day: int = 24, hour: int = 12, minute: int = 0) -> float:
    return datetime(2026, 12, day, hour, minute, tzinfo=IST).timestamp()


NOW = ts(25, 18)


def run(sid: str, **kw) -> CodingSession:
    """A finished run recorded with the new fields."""
    base = dict(
        id=sid, backend="claude_code", task="t", status="coding_done", requester="u1",
        created_at=ts(), updated_at=ts(), finished_at=ts(), repo="r", source="api",
        work_id="w1", stage="implement",
    )
    return CodingSession(**{**base, **kw})


def live(sid: str, status: str, idle_min: float = 1, **kw) -> CodingSession:
    return run(sid, status=status, finished_at=None, updated_at=NOW - idle_min * 60, **kw)


def item(work_id: str = "w1", **kw) -> WorkItem:
    new = WorkflowEngine(default_specs()).new_item(repo="r", slug=work_id, branch="b")
    return replace(new, id=work_id, **kw)


def stages(**states: StageState) -> dict:
    return {**item().stages, **states}


def out(sessions=(), items=(), date_from=DAY, date_to=DAY, **kw) -> dict:
    return rollup(list(sessions), list(items), now=NOW, date_from=date_from, date_to=date_to, **kw)


def day(sessions=(), items=(), **kw) -> dict:
    return out(sessions, items, **kw)["days"][0]


# -- days --------------------------------------------------------------------


def test_ist_day_boundary():
    got = out([run("a", finished_at=ts(23, 23, 50)), run("b", finished_at=ts(24, 0, 10))],
              date_from=date(2026, 12, 23))
    assert got["timezone"] == "Asia/Kolkata"
    assert [(d["date"], d["runIds"]) for d in got["days"]] == [
        ("2026-12-23", ["a"]), ("2026-12-24", ["b"])]


def test_runs_outside_the_range_and_unfinished_runs_are_not_on_a_day():
    got = out([run("a", finished_at=ts(22)), live("b", "running")])
    assert got["days"][0]["runs"]["total"] == 0
    assert got["days"][0]["runIds"] == []
    assert got["failures"] == []


def test_finished_run_moved_to_review_stays_on_its_day():
    assert day([run("a", status="review")])["runIds"] == ["a"]


def test_old_finished_row_is_dated_by_updated_at_and_counted_approximate():
    old = run("a", finished_at=None, source=None, updated_at=ts(24), stage=None)
    got = out([old])
    assert got["days"][0]["runIds"] == ["a"]
    assert got["approximateDays"] == 1
    assert old.source is None and old.finished_at is None  # never written back


def test_empty_range_has_a_row_per_day():
    got = out([run("seed", created_at=ts(20), finished_at=ts(20))], date_from=date(2026, 12, 23))
    assert [d["date"] for d in got["days"]] == ["2026-12-23", "2026-12-24"]
    empty = got["days"][0]
    assert empty["runs"] == {"total": 0, "passed": 0, "failed": 0, "notJudged": 0,
                             "retries": 0, "rerunsAsked": 0, "passRate": None}
    assert empty["work"] == {"touched": 0, "finished": 0, "passRate": None}
    assert empty["outcome"] == {"designsApproved": 0, "prsOpened": 0, "prsMerged": None,
                                "filesChanged": 0, "linesAdded": 0, "linesRemoved": 0,
                                "runsWithoutDiff": 0}
    assert empty["cost"] == {"usd": None, "medianMinutes": None, "skillsMissedRuns": 0,
                             "skillsUncheckedRuns": 0, "runsWithoutCost": 0, "runsWithoutTime": 0}


# -- runs and work -----------------------------------------------------------


def test_exit_zero_failed_stage_is_a_stage_check_failure():
    got = out([run("a", verdict="failed", failure_codes=["no_commits", "missing_skill"])])
    assert got["days"][0]["runs"]["failed"] == 1
    assert got["days"][0]["cost"]["skillsMissedRuns"] == 1
    assert got["failures"] == [{"group": "stage_check", "runs": 1, "workItems": 1, "example": "a",
                                "codes": ["missing_skill", "no_commits"]}]


def test_eighty_retries_are_one_work_item():
    runs = [run(f"c{i:02}", created_at=ts() + i, finished_at=ts() + i, status="failed",
                error="exit_1") for i in range(80)]
    got = out(runs)
    assert got["days"][0]["runs"]["total"] == 80
    assert got["days"][0]["runs"]["retries"] == 79
    assert got["days"][0]["work"]["touched"] == 1
    assert got["failures"] == [{"group": "agent_exit", "runs": 80, "workItems": 1,
                                "example": "c79"}]


def test_retries_look_at_all_history_per_work_item_and_stage():
    got = day([
        run("first", created_at=ts(20), finished_at=ts(20)),
        run("again", created_at=ts(24, 9)),
        run("other-stage", stage="review"),
        run("other-work", work_id="w2"),
        run("loose-1", work_id=None),
        run("loose-2", work_id=None),
    ])
    assert got["runs"]["retries"] == 1


def test_old_rows_take_the_stage_from_the_session_phase():
    policy = default_session_policy(phase="test")
    old = run("a", stage=None, session_policy=policy, created_at=ts(24, 8))
    assert day([old, run("b", stage="test")])["runs"]["retries"] == 1


def test_asked_reruns_are_counted_apart_from_retries():
    got = day([run("a", created_at=ts(24, 8)), run("b", rerun_asked=True)])
    assert (got["runs"]["retries"], got["runs"]["rerunsAsked"]) == (0, 1)


def test_pass_rates_for_runs_and_work():
    got = day([
        run("a", verdict="failed", finished_at=ts(24, 9)),
        run("b", verdict="passed", finished_at=ts(24, 10)),  # last judged run of w1
        run("c", finished_at=ts(24, 11)),  # not judged: left out
        run("d", work_id="w2", verdict="failed"),
        run("e", work_id="w3"),
    ])
    assert got["runs"] == {"total": 5, "passed": 1, "failed": 2, "notJudged": 2, "retries": 2,
                           "rerunsAsked": 0, "passRate": pytest.approx(1 / 3, abs=1e-4)}
    assert got["work"] == {"touched": 3, "finished": 0, "passRate": 0.5}


def test_work_finished_on_its_day():
    seed = run("seed", created_at=ts(20), finished_at=ts(20))
    assert day([seed], [item(finished_at=ts())])["work"]["finished"] == 1
    assert day([seed], [item(finished_at=ts(23))])["work"]["finished"] == 0


def test_missing_facts_are_null_not_zero():
    got = day([run("a", finished_at=None, source=None)])
    assert got["cost"] == {"usd": None, "medianMinutes": None, "skillsMissedRuns": None,
                           "skillsUncheckedRuns": 1, "runsWithoutCost": 1, "runsWithoutTime": 1}
    assert got["runs"]["passRate"] is None
    assert got["work"]["passRate"] is None
    assert got["outcome"]["filesChanged"] is None
    assert got["outcome"]["linesAdded"] is None
    assert got["outcome"]["linesRemoved"] is None


def test_cost_and_median_time():
    got = day([
        run("resumed", cost_usd=1.0, duration_ms=120_000),  # one run, segments already added
        run("b", cost_usd=0.5, duration_ms=360_000),
        run("killed", cost_usd=0.25, duration_ms=1_000, cost_partial=True),
        run("unmeasured"),
    ])
    assert got["runs"]["total"] == 4
    assert got["cost"]["usd"] == 1.75  # the known part of the partial run is still spent money
    assert got["cost"]["medianMinutes"] == 4.0  # a partial duration is not the run's time
    assert got["cost"]["runsWithoutCost"] == 2


def test_files_are_unique_per_work_item_and_lines_are_summed():
    def diff(added, removed, *paths):
        return {"files": [{"path": p, "added": 0, "removed": 0} for p in paths],
                "added": added, "removed": removed}

    got = day([
        run("a", diff_stats=diff(10, 1, "x.py", "PLAN.md")),
        run("b", diff_stats=diff(5, 2, "x.py")),
        run("c", work_id="w2", diff_stats=diff(0, 0, "x.py")),
        run("d"),
    ])
    assert got["outcome"]["filesChanged"] == 3
    assert (got["outcome"]["linesAdded"], got["outcome"]["linesRemoved"]) == (15, 3)


def test_skills_are_not_measured_when_no_run_was_judged():
    cost = day([run("a"), run("b")])["cost"]
    assert (cost["skillsMissedRuns"], cost["skillsUncheckedRuns"]) == (None, 2)


def test_unchecked_runs_are_counted_beside_the_missed_skills():
    cost = day([run("a", verdict="passed"), run("b")])["cost"]
    assert (cost["skillsMissedRuns"], cost["skillsUncheckedRuns"]) == (0, 1)


def test_totals_say_how_many_runs_lack_a_diff_or_a_time():
    stats = {"files": [{"path": "x", "added": 2, "removed": 0}], "added": 2, "removed": 0}
    got = day([
        run("a", diff_stats=stats, duration_ms=60_000),
        run("b", duration_ms=5, cost_partial=True),
        run("c"),
    ])
    assert got["outcome"]["runsWithoutDiff"] == 2
    assert (got["outcome"]["filesChanged"], got["outcome"]["linesAdded"]) == (1, 2)
    assert got["cost"]["runsWithoutTime"] == 2


def test_lines_are_not_measured_when_every_run_lacks_a_diff():
    got = day([run("a"), run("b")])["outcome"]
    assert got["runsWithoutDiff"] == 2
    assert (got["filesChanged"], got["linesAdded"], got["linesRemoved"]) == (None, None, None)


# -- outcome -----------------------------------------------------------------


def test_a_day_with_only_an_approval_shows_it():
    approval = {"by": "human:a", "at": ts(), "withdrawn_at": None}
    got = day(items=[item(approvals=[approval])])
    assert got["outcome"]["designsApproved"] == 1
    assert got["runs"]["total"] == 0


def test_a_withdrawn_approval_and_its_redo_count_once():
    approvals = [{"by": "human:a", "at": ts(24, 9), "withdrawn_at": ts(24, 9, 1)},
                 {"by": "human:a", "at": ts(24, 10), "withdrawn_at": None}]
    assert day(items=[item(approvals=approvals)])["outcome"]["designsApproved"] == 1


def test_a_pr_is_counted_once():
    got = day(
        [run("a", pr_opened_at=ts()), run("b", work_id="w2", pr_opened_at=ts()),
         run("c", work_id=None, pr_opened_at=ts()), run("d", work_id="w3", pr_url="u")],
        [item(pr_opened_at=ts()), item("w4", pr_opened_at=ts())],
    )
    assert got["outcome"]["prsOpened"] == 4
    assert got["outcome"]["prsMerged"] is None


def test_a_pr_already_counted_on_an_earlier_day_is_not_counted_again():
    got = day([run("a", pr_opened_at=ts())], [item(pr_opened_at=ts(23))])
    assert got["outcome"]["prsOpened"] == 0


def test_a_rolled_back_approval_never_redone_does_not_count():
    approvals = [{"by": "human:a", "at": ts(24, 9), "withdrawn_at": ts(24, 9, 1)}]
    got = day([run("a")], [item(approvals=approvals)])
    assert got["outcome"]["designsApproved"] == 0


def test_an_approval_redone_the_next_day_counts_only_there():
    approvals = [{"by": "human:a", "at": ts(23), "withdrawn_at": ts(23, 12, 1)},
                 {"by": "human:a", "at": ts(24), "withdrawn_at": None}]
    seed = run("seed", created_at=ts(20), finished_at=ts(20))
    got = out([seed], [item(approvals=approvals)], date_from=date(2026, 12, 23))
    assert [d["outcome"]["designsApproved"] for d in got["days"]] == [0, 1]


# -- eval and repo filters ---------------------------------------------------


def test_evals_hidden_unless_asked():
    approval = {"by": "human:a", "at": ts(), "withdrawn_at": None}
    sessions = [
        run("auto", source="eval", follow_up=True, verdict="failed"),
        run("old-eval", work_id="w2", source=None, requester="service:evals", finished_at=None),
        run("old-no-push", work_id="w3", source=None, no_push=True, finished_at=None),
        live("live-eval", "running", work_id="w4", source="eval"),
    ]
    items = [item(approvals=[approval], finished_at=ts(), pr_opened_at=ts())]

    hidden = out(sessions, items)
    assert hidden["days"][0]["runs"]["total"] == 0
    assert hidden["days"][0]["work"]["finished"] == 0
    assert hidden["days"][0]["outcome"]["designsApproved"] == 0
    assert hidden["days"][0]["outcome"]["prsOpened"] == 0
    assert hidden["failures"] == []
    assert hidden["now"]["running"] == 0
    assert hidden["approximateDays"] == 0

    shown = out(sessions, items, include_eval=True)
    assert shown["days"][0]["runs"]["total"] == 3
    assert shown["days"][0]["work"]["finished"] == 1
    assert shown["now"]["running"] == 1


def test_repo_filter():
    got = out([run("a"), run("b", repo="other", work_id="w2")],
              [item("w2", repo="other", finished_at=ts())], repo="r")
    assert got["days"][0]["runIds"] == ["a"]
    assert got["days"][0]["work"]["finished"] == 0


# -- failures ----------------------------------------------------------------


@pytest.mark.parametrize("error, group", [
    ("required skill or rules not installed: x", "setup"),
    ("workspace_failed: boom", "setup"),
    ("spawn_failed: boom", "setup"),
    ("backend_unavailable", "setup"),
    ("queue_admit_failed", "setup"),
    ("backend_not_spawnable", "setup"),
    ("skill_gate_disarmed: .claude/settings.json sets env vars", "setup"),
    ("worker_error: TypeError", "lost_worker"),
    ("worker_lost", "lost_worker"),
    ("worker_terminated", "lost_worker"),
    ("store_unavailable", "lost_worker"),
    ("limit_hit", "limit"),
    ("exit_137", "agent_exit"),
    ("something else", "other"),
    (None, None),
])
def test_failure_groups(error, group):
    assert failure_group(run("a", error=error)) == group


def test_failure_group_order():
    assert failure_group(run("a", error="exit_1", verdict="failed")) == "agent_exit"
    assert failure_group(run("a", error="odd", verdict="failed")) == "stage_check"


def test_failures_are_listed_most_frequent_first():
    got = out([run("a", error="exit_1"), run("b", error="spawn_failed: x", work_id=None),
               run("c", error="spawn_failed: y", work_id=None, finished_at=ts(24, 13))])
    assert got["failures"] == [
        {"group": "setup", "runs": 2, "workItems": 2, "example": "c"},
        {"group": "agent_exit", "runs": 1, "workItems": 1, "example": "a"},
    ]


# -- now ---------------------------------------------------------------------


def test_waiting_and_stuck():
    plan_passed = StageState(status="passed")
    exhausted = StageState(status="failed", attempts=99, failures=[Failure("x", "y")])
    items = [
        item("design", stages=stages(plan=plan_passed)),
        item("blocked", stages=stages(plan=exhausted)),
        item("idle-item"),
    ]
    question = PendingPrompt(question="?", options=[], recommended="", phase="plan")
    sessions = [
        live("q", "waiting_for_user", work_id="question", pending_prompt=question),
        live("qp", "paused", work_id="question-paused", pause_reason="awaiting_answer"),
        live("ci", "paused", work_id="ci", pause_reason="awaiting_approval"),
        live("dead", "paused", work_id="dead", pause_reason="worker_terminated"),
        live("idle", "running", idle_min=31, work_id="idle"),
        live("old-queue", "queued", idle_min=16, work_id="queue"),
        live("busy", "running", idle_min=5, work_id="busy"),
        live("new-queue", "queued", idle_min=5, work_id="fresh"),
    ]
    now = out(sessions, items)["now"]

    assert now["running"] == 2
    assert {w["workId"]: w["why"] for w in now["waiting"]} == {
        "question": "question", "question-paused": "question", "ci": "ci_approval",
        "design": "design", "blocked": "blocked",
    }
    assert len(now["waiting"]) == 5
    assert {s["sessionId"]: s["why"] for s in now["stuck"]} == {
        "dead": "worker_terminated", "idle": "idle", "old-queue": "queued",
    }


def test_a_work_item_waits_once():
    question = PendingPrompt(question="?", options=[], recommended="", phase="plan")
    got = out([live("q", "waiting_for_user", pending_prompt=question)],
              [item(stages=stages(plan=StageState(status="passed")))])["now"]
    assert got["waiting"] == [{"workId": "w1", "why": "question", "sessionId": "q"}]


def test_a_finished_run_with_an_old_question_is_not_waiting():
    question = PendingPrompt(question="?", options=[], recommended="", phase="plan")
    assert out([run("a", status="cancelled", pending_prompt=question)])["now"]["waiting"] == []


# -- privacy -----------------------------------------------------------------


def test_no_task_text_in_the_answer():
    secret = "SECRET-TASK"
    question = PendingPrompt(question=secret, options=[secret], recommended=secret, phase="plan")
    text = dict(task=secret, logs=[secret], work_summary=secret, requester=secret)
    failed = StageState(status="failed", attempts=99, failures=[Failure("x", secret)])
    got = out(
        [run("a", error=f"spawn_failed: {secret}", **text),
         live("q", "waiting_for_user", pending_prompt=question, **text)],
        [item("w2", stages=stages(plan=failed))],
    )
    assert got["failures"] and got["now"]["waiting"]
    assert secret not in json.dumps(got)


def test_an_eval_requester_is_an_eval_whatever_source_was_copied_from_an_old_run():
    assert day([run("a", source="api", requester="service:evals")])["runs"]["total"] == 0


def test_hidden_eval_runs_do_not_make_real_runs_retries():
    sessions = [run("eval", source="eval", created_at=ts(24, 8)), run("real", created_at=ts(24, 9))]
    assert day(sessions)["runs"]["retries"] == 0
    assert day(sessions, include_eval=True)["runs"]["retries"] == 1


def test_old_row_in_review_is_a_finished_run():
    got = out([run("a", status="review", finished_at=None, source=None, stage=None)])
    assert got["days"][0]["runIds"] == ["a"]
    assert got["approximateDays"] == 1


# -- facts never recorded ----------------------------------------------------


def _counts(row: dict) -> tuple:
    return (row["outcome"]["designsApproved"], row["work"]["finished"], row["outcome"]["prsOpened"])


def _all_passed() -> dict:
    return {name: StageState(status="passed") for name in item().stages}


def test_facts_without_a_date_are_counted_apart():
    old = [
        item("approved", plan_approved_by="human:a"),
        item("done", stages=_all_passed()),
        item("pr", pr_url="u"),
    ]
    dated = [
        item("approved-2", plan_approved_by="human:a",
             approvals=[{"by": "human:a", "at": ts(), "withdrawn_at": None}]),
        item("done-2", stages=_all_passed(), finished_at=ts()),
        item("pr-2", pr_url="u", pr_opened_at=ts()),
        item("pr-on-run", pr_url="u"),  # its run has the date
        item("open"),
    ]
    got = out([run("a", work_id="pr-on-run", pr_opened_at=ts())], old + dated)
    assert got["undated"] == {"designsApproved": 1, "finishedWork": 1, "prsOpened": 1}


def test_undated_follows_the_repo_and_eval_filters():
    items = [item("w1", plan_approved_by="human:a", pr_url="u", stages=_all_passed()),
             item("w2", repo="other", plan_approved_by="human:a", pr_url="u")]
    sessions = [run("e", source="eval")]
    none = {"designsApproved": 0, "finishedWork": 0, "prsOpened": 0}
    assert out(sessions, items, repo="r")["undated"] == none  # w1 is an eval's
    assert out(sessions, items, repo="r", include_eval=True)["undated"] == {
        "designsApproved": 1, "finishedWork": 1, "prsOpened": 1}


def test_days_before_recording_started_are_null_not_zero():
    old = run("old", source=None, finished_at=None, created_at=ts(21), updated_at=ts(21))
    first = run("first", created_at=ts(23), finished_at=ts(23))
    got = out([old, first], date_from=date(2026, 12, 22), repo="r")
    assert [_counts(d) for d in got["days"]] == [(None, None, None), (0, 0, 0), (0, 0, 0)]


def test_a_dated_fact_before_recording_started_is_still_counted():
    got = out(items=[item(finished_at=ts())])
    assert _counts(got["days"][0]) == (None, 1, None)


def test_the_first_recorded_day_does_not_depend_on_the_filters():
    got = out([run("a", repo="other", source="eval", created_at=ts(20), finished_at=ts(20))],
              repo="r")
    assert _counts(got["days"][0]) == (0, 0, 0)
