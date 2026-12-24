"""Read-only views of a work item, built from its sessions. Pure."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from am_dev_agent.adapters.coding.skill_gate import has_skill
from am_dev_agent.adapters.session_policy.required_skills import gate_enabled, required_for
from am_dev_agent.adapters.coding.stream_detail import merge_stats
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.model import FINISHED, Blocked, Done, Wait, WorkItem


def design_snapshot(item: WorkItem, get_session: Callable[[str], Any]) -> dict[str, Any]:
    """The latest stored design and its tasks, newest plan session first."""
    plan = item.stages.get("plan")
    for session_id in reversed(plan.session_ids if plan is not None else []):
        session = get_session(session_id)
        result = getattr(session, "result", None)
        if not isinstance(result, dict) or not result.get("design"):
            continue
        inner = result.get("plan")
        tasks = (inner if isinstance(inner, dict) else result).get("todo")
        return {
            "design": result["design"],
            "tasks": tasks if isinstance(tasks, list) else [],
            "approvedBy": item.plan_approved_by,
        }
    return {"design": "", "tasks": [], "approvedBy": item.plan_approved_by}


_WORKING = frozenset({"queued", "starting", "running", "waiting_for_user"})
_STOPPED = frozenset({"failed", "cancelled", "paused", "unavailable", "checks_failed"})


def stage_sessions(item: WorkItem, sessions: Mapping[str, Any], stage: str) -> list[str]:
    """Session ids of a stage, oldest first.

    The item records a session only when it finishes, so the running one is found
    by its work id and phase.
    """
    state = item.stages.get(stage)
    ids = [i for i in (state.session_ids if state is not None else []) if i in sessions]
    live = sorted(
        (s for s in sessions.values()
         if s.work_id == item.id and s.session_policy.phase == stage and s.id not in ids),
        key=lambda s: s.created_at,
    )
    return ids + [s.id for s in live]


def _state(item: WorkItem, sessions: Mapping[str, Any], engine: WorkflowEngine) -> tuple[str | None, str, str | None]:
    action = engine.next_action(item)
    if isinstance(action, Done):
        return None, "done", None
    if isinstance(action, Blocked):
        return action.stage, "blocked", action.reason
    ids = stage_sessions(item, sessions, action.stage)
    status = sessions[ids[-1]].status if ids else None
    if status in _WORKING:
        return action.stage, "running", None
    if isinstance(action, Wait) and action.reason == "awaiting_approval":
        return action.stage, "waiting_approval", None
    if status in _STOPPED:
        return action.stage, "stalled", sessions[ids[-1]].error
    return action.stage, "running" if isinstance(action, Wait) else "ready", None


def _tasks(item: WorkItem, sessions: Mapping[str, Any]) -> list[dict[str, Any]]:
    for session_id in reversed(stage_sessions(item, sessions, "plan")):
        result = sessions[session_id].result
        plan = result.get("plan") if isinstance(result, dict) else None
        if isinstance(plan, dict) and isinstance(plan.get("todo"), list) and plan["todo"]:
            return plan["todo"]
    return []


def _skills(sessions: list[Any]) -> dict[str, Any]:
    suggested = list(dict.fromkeys(
        k for s in sessions for k in s.session_policy.suggested_skills))
    recorded = [s.used_skills for s in sessions if s.used_skills is not None]
    used = list(dict.fromkeys(k for r in recorded for k in r)) if recorded else None
    required = list(dict.fromkeys(
        k for s in sessions if gate_enabled()
        for k in required_for(s.session_policy.phase, s.task)))
    return {
        "suggested": suggested,
        "used": used,
        "required": required,
        "missing": None if used is None else [
            k for k in required
            if not has_skill([n for s in sessions for n in s.loaded_skills], k)],
        # A plugin skill is reported as "plugin:name".
        "notUsed": None if used is None else [
            k for k in suggested if k not in used and k not in {u.split(":")[-1] for u in used}
        ],
    }


def _changes(sessions: list[Any]) -> dict[str, Any]:
    total: dict[str, Any] = {"files": [], "added": 0, "removed": 0}
    for s in sessions:
        total = merge_stats(total, s.diff_stats) if s.diff_stats else total
    return total


def work_sessions(item: WorkItem, store: Any, get_session: Callable[[str], Any]) -> dict[str, Any]:
    """The item's sessions: the newest ones listed, plus any it recorded earlier."""
    sessions = {s.id: s for s in store.list(limit=200) if s.work_id == item.id}
    for stage in item.stages.values():
        for session_id in stage.session_ids:
            if session_id not in sessions and (found := get_session(session_id)):
                sessions[session_id] = found
    return sessions


def build_progress(
    item: WorkItem,
    sessions: Mapping[str, Any],
    engine: WorkflowEngine,
    *,
    todos: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Where the work item is, what is done and what is left. A missing session is left out."""
    current, state, reason = _state(item, sessions, engine)
    stages = []
    for name, stage in item.stages.items():
        ids = stage_sessions(item, sessions, name)
        files = {f for i in ids for f in sessions[i].changed_files}
        stages.append({
            "name": name,
            "status": stage.status,
            "attempts": stage.attempts,
            "sessionIds": ids,
            "changedFiles": sorted(files),
            "skills": _skills([sessions[i] for i in ids]),
            "changes": _changes([sessions[i] for i in ids]),
            "summary": next(
                (sessions[i].work_summary for i in reversed(ids) if sessions[i].work_summary), ""
            ),
            "failures": [{"code": f.code, "message": f.message} for f in stage.failures],
        })
    return {
        "workId": item.id,
        "repo": item.repo,
        "slug": item.slug,
        "currentStage": current,
        "state": state,
        "blockedReason": reason,
        "completed": [n for n, s in item.stages.items() if s.status in FINISHED],
        "stages": stages,
        # Oldest first: a rework session on an earlier stage comes after later ones.
        "timeline": sorted(
            (i for s in stages for i in s["sessionIds"]), key=lambda i: sessions[i].created_at
        ),
        "tasks": todos or _tasks(item, sessions),
        "prUrl": item.pr_url,
        "updatedAt": item.updated_at,
        "autopilot": item.autopilot,
        "decisions": sorted(
            (d for s in stages for i in s["sessionIds"] for d in sessions[i].decisions),
            key=lambda d: d.get("at", 0),
        ),
    }
