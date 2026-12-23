"""Read-only views of a work item, built from its sessions. Pure."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from am_dev_agent.adapters.workflow.model import WorkItem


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
