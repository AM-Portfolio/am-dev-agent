"""Daily numbers about runs and work. Pure: no I/O, no clock, nothing written back.

The definitions are decided here (DESIGN.md 3.2). A missing fact is None, never 0.
The answer carries ids, counts and reason codes only, never task or error text.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from statistics import median
from typing import Any

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.intake.models import derive_source
from am_dev_agent.adapters.session_store.patching import FINISHED_STATUSES
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import FINISHED, Blocked, Wait, WorkItem
from am_dev_agent.adapters.workflow.stages import default_specs

IST = timezone(timedelta(hours=5, minutes=30))
RUNNING_IDLE_SEC = 30 * 60
QUEUED_IDLE_SEC = 15 * 60
_LIVE = frozenset({"queued", "running", "waiting_for_user", "paused"})
# (group, error prefixes); the first match wins, before the stage check.
_ERROR_GROUPS = (
    ("setup", ("required skill or rules not installed", "workspace_failed", "spawn_failed",
               "backend_unavailable", "queue_admit_failed", "backend_not_spawnable",
               "skill_gate_disarmed")),
    ("lost_worker", ("worker_error", "worker_lost", "worker_terminated", "store_unavailable")),
    ("limit", ("limit_hit",)),
    ("agent_exit", ("exit_",)),
)
_GROUP_ORDER = ("setup", "lost_worker", "limit", "agent_exit", "stage_check", "other")


def failure_group(s: CodingSession) -> str | None:
    """The one group a failed run belongs to; None when it did not fail."""
    error = s.error or ""
    if not error and s.verdict != "failed":
        return None
    for group, prefixes in _ERROR_GROUPS:
        if error.startswith(prefixes):
            return group
    return "stage_check" if s.verdict == "failed" else "other"


def rollup(
    sessions: list[CodingSession],
    items: list[WorkItem],
    *,
    now: float,
    date_from: date,
    date_to: date,
    repo: str | None = None,
    include_eval: bool = False,
) -> dict:
    """`sessions`: every finished run ever (retries need history) plus all live ones."""
    # Over every run, before the filters: when recording started does not depend on them.
    recorded = min((_day(s.created_at) for s in sessions if s.source), default=date.max)
    hidden_work: set[str] = set()
    if not include_eval:
        # An item is an eval's when every run it has is one.
        real = {s.work_id for s in sessions if not _is_eval(s)}
        hidden_work = {s.work_id for s in sessions if s.work_id and s.work_id not in real}
        sessions = [s for s in sessions if not _is_eval(s)]
    retries = _retries(sessions)  # over the runs that are shown, before the repo filter
    if repo:
        sessions = [s for s in sessions if s.repo == repo]
        items = [i for i in items if i.repo == repo]
    items = [i for i in items if i.id not in hidden_work]

    runs: dict[date, list[CodingSession]] = defaultdict(list)
    for s in sorted(sessions, key=lambda s: (_ended_at(s), s.id)):
        if _is_finished(s) and date_from <= _day(_ended_at(s)) <= date_to:
            runs[_day(_ended_at(s))].append(s)
    in_range = [s for group in runs.values() for s in group]

    finished_work = _count_days(i.finished_at for i in items)
    # A withdrawn approval (failed launch, or a new design) is not counted.
    approved = _count_days(
        a["at"] for i in items for a in i.approvals if a.get("withdrawn_at") is None
    )
    prs = _count_days(_pr_times(sessions, items))
    days = []
    for n in range((date_to - date_from).days + 1):
        d = date_from + timedelta(days=n)
        row = _day_row(d, runs.get(d, []), retries,
                       finished=finished_work[d], approved=approved[d], prs=prs[d])
        if d < recorded:  # nothing was recorded yet: a 0 would be a guess
            for part, key in (("work", "finished"), ("outcome", "designsApproved"),
                              ("outcome", "prsOpened")):
                row[part][key] = row[part][key] or None
        days.append(row)
    return {
        "timezone": "Asia/Kolkata",
        "now": _now(sessions, items, now),
        "days": days,
        "failures": _failures(in_range),
        "approximateDays": sum(1 for s in in_range if s.finished_at is None),
        "undated": _undated(sessions, items),
    }


def _undated(sessions: list[CodingSession], items: list[WorkItem]) -> dict:
    """Work items with a fact that has no date, so it is on no day."""
    pr_dated = {s.work_id for s in sessions if s.pr_opened_at is not None}
    return {
        "designsApproved": sum(1 for i in items if i.plan_approved_by and not i.approvals),
        "finishedWork": sum(
            1 for i in items
            if i.finished_at is None and i.stages
            and all(st.status in FINISHED for st in i.stages.values())
        ),
        "prsOpened": sum(
            1 for i in items
            if i.pr_url and i.pr_opened_at is None and i.id not in pr_dated
        ),
    }


def _day(ts: float) -> date:
    return datetime.fromtimestamp(ts, IST).date()


def _ended_at(s: CodingSession) -> float:
    return s.finished_at if s.finished_at is not None else s.updated_at


def _is_finished(s: CodingSession) -> bool:
    if s.finished_at is not None or s.status in FINISHED_STATUSES:
        return True
    # An old row waiting for its merge: the run itself is over.
    return s.source is None and s.status == "review"


def _count_days(times: Any) -> defaultdict[date, int]:
    counts: defaultdict[date, int] = defaultdict(int)
    for at in times:
        if at is not None:
            counts[_day(at)] += 1
    return counts


def _task_key(s: CodingSession) -> str:
    """The work item, or the run itself when it has none."""
    return s.work_id or s.id


def _is_eval(s: CodingSession) -> bool:
    # Derived on read, never stored: an old row has no source, and a later stage of an
    # old eval run was saved with the default one.
    return derive_source(s.source or "", s.requester, s.no_push) == "eval"


def _retries(sessions: list[CodingSession]) -> set[str]:
    """Ids of runs beyond the first for their work item and stage, not asked for."""
    seen: set[tuple[str, str]] = set()
    out: set[str] = set()
    for s in sorted(sessions, key=lambda s: (s.created_at, s.id)):
        stage = (s.stage or s.session_policy.phase or "").strip().lower()
        if not s.work_id or not stage:
            continue
        if (s.work_id, stage) in seen and not s.rerun_asked:
            out.add(s.id)
        seen.add((s.work_id, stage))
    return out


def _pr_times(sessions: list[CodingSession], items: list[WorkItem]) -> list[float]:
    """When each PR was first recorded, once per work item (or run without one)."""
    first: dict[str, float] = {}
    found = [(i.id, i.pr_opened_at) for i in items]
    found += [(_task_key(s), s.pr_opened_at) for s in sessions]
    for key, at in found:
        if at is not None:
            first[key] = min(at, first.get(key, at))
    return list(first.values())


def _ratio(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def _day_row(
    d: date, runs: list[CodingSession], retries: set[str], *, finished: int, approved: int, prs: int
) -> dict:
    passed = sum(1 for s in runs if s.verdict == "passed")
    failed = sum(1 for s in runs if s.verdict == "failed")
    # `runs` is in finishing order, so the last judged verdict of an item stays.
    judged = {s.work_id: s.verdict for s in runs
              if s.work_id and s.verdict in {"passed", "failed"}}
    costs = [s.cost_usd for s in runs if s.cost_usd is not None]
    # A partial duration is not the run's time.
    durations = [s.duration_ms for s in runs if s.duration_ms is not None and not s.cost_partial]
    unchecked = len(runs) - passed - failed  # skills are only checked when a run is judged
    diffs = [(_task_key(s), s.diff_stats) for s in runs if s.diff_stats]
    unmeasured = bool(runs) and not diffs
    paths = {(key, f["path"]) for key, stats in diffs for f in stats.get("files", [])}
    return {
        "date": d.isoformat(),
        "work": {
            "touched": len({s.work_id for s in runs if s.work_id}),
            "finished": finished,
            "passRate": _ratio(sum(1 for v in judged.values() if v == "passed"), len(judged)),
        },
        "runs": {
            "total": len(runs),
            "passed": passed,
            "failed": failed,
            "notJudged": unchecked,
            "retries": sum(1 for s in runs if s.id in retries),
            "rerunsAsked": sum(1 for s in runs if s.rerun_asked),
            "passRate": _ratio(passed, passed + failed),
        },
        "outcome": {
            "designsApproved": approved,
            "prsOpened": prs,
            "prsMerged": None,  # merges are not recorded
            "filesChanged": None if unmeasured else len(paths),
            "linesAdded": None if unmeasured else sum(s.get("added", 0) for _, s in diffs),
            "linesRemoved": None if unmeasured else sum(s.get("removed", 0) for _, s in diffs),
            "runsWithoutDiff": len(runs) - len(diffs),
        },
        "cost": {
            "usd": round(sum(costs), 4) if costs else None,
            "medianMinutes": round(median(durations) / 60_000, 1) if durations else None,
            "skillsMissedRuns": None if runs and unchecked == len(runs)
            else sum(1 for s in runs if "missing_skill" in s.failure_codes),
            "skillsUncheckedRuns": unchecked,
            "runsWithoutCost": sum(1 for s in runs if s.cost_usd is None or s.cost_partial),
            "runsWithoutTime": len(runs) - len(durations),
        },
        "runIds": [s.id for s in runs],
    }


def _failures(runs: list[CodingSession]) -> list[dict]:
    groups: dict[str, list[CodingSession]] = defaultdict(list)
    for s in sorted(runs, key=lambda s: (_ended_at(s), s.id)):
        group = failure_group(s)
        if group:
            groups[group].append(s)
    out = []
    for group in sorted(groups, key=lambda g: (-len(groups[g]), _GROUP_ORDER.index(g))):
        found = groups[group]
        row: dict[str, Any] = {
            "group": group,
            "runs": len(found),
            "workItems": len({_task_key(s) for s in found}),
            "example": found[-1].id,
        }
        if group == "stage_check":
            row["codes"] = sorted({code for s in found for code in s.failure_codes})
        out.append(row)
    return out


def _now(sessions: list[CodingSession], items: list[WorkItem], now: float) -> dict:
    """What is running, what waits for a person, and what is stuck."""
    running = 0
    waiting: dict[str, dict] = {}  # one entry per work item; the first reason stays
    approvals: list[CodingSession] = []
    stuck: list[dict] = []
    for s in sorted(sessions, key=lambda s: (s.created_at, s.id)):
        if s.status not in _LIVE:
            continue
        running += s.status == "running"
        asked = s.status == "paused" and (
            s.pending_prompt is not None or s.pause_reason == "awaiting_answer"
        )
        why = None
        if s.status == "waiting_for_user" or asked:
            waiting.setdefault(_task_key(s), _wait(s, "question"))
        elif s.status == "paused" and s.pause_reason == "awaiting_approval":
            approvals.append(s)
        elif s.status == "paused":
            why = s.pause_reason or "paused"
        elif s.status == "running" and now - s.updated_at >= RUNNING_IDLE_SEC:
            why = "idle"
        elif s.status == "queued" and now - s.updated_at >= QUEUED_IDLE_SEC:
            why = "queued"
        if why:
            stuck.append({"workId": s.work_id, "sessionId": s.id, "why": why})

    engine = WorkflowEngine(default_specs())
    for item in sorted(items, key=lambda i: (i.created_at, i.id)):
        action = engine.next_action(item)
        if isinstance(action, Wait) and action.reason == "awaiting_approval":
            waiting.setdefault(item.id, {"workId": item.id, "why": "design"})
        elif isinstance(action, Blocked):
            waiting.setdefault(item.id, {"workId": item.id, "why": "blocked"})
    for s in approvals:
        waiting.setdefault(_task_key(s), _wait(s, "ci_approval"))
    return {"running": running, "waiting": list(waiting.values()), "stuck": stuck}


def _wait(s: CodingSession, why: str) -> dict:
    return {"workId": s.work_id, "why": why, "sessionId": s.id}
