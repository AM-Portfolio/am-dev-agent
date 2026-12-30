"""WorkItem <-> JSON-safe dict, shared by the memory and pg stores."""

from __future__ import annotations

from typing import Any

from am_dev_agent.adapters.workflow.model import Failure, StageState, WorkItem


def _stage_to_dict(st: StageState) -> dict[str, Any]:
    return {
        "status": st.status,
        "attempts": st.attempts,
        "failures": [{"code": f.code, "message": f.message} for f in st.failures],
        "session_ids": list(st.session_ids),
        "skip_reason": st.skip_reason,
        "skipped_by": st.skipped_by,
        "required": st.required,
    }


def _stage_from_dict(d: dict[str, Any]) -> StageState:
    return StageState(
        status=d.get("status") or "pending",
        attempts=int(d.get("attempts") or 0),
        failures=[Failure(str(f["code"]), str(f.get("message") or "")) for f in d.get("failures") or []],
        session_ids=[str(s) for s in d.get("session_ids") or []],
        skip_reason=d.get("skip_reason"),
        skipped_by=d.get("skipped_by"),
        required=bool(d.get("required", True)),
    )


def work_item_to_dict(item: WorkItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "repo": item.repo,
        "slug": item.slug,
        "branch": item.branch,
        "stages": {name: _stage_to_dict(st) for name, st in item.stages.items()},
        "pr_url": item.pr_url,
        "version": item.version,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "plan_approved_by": item.plan_approved_by,
        "autopilot": item.autopilot,
        "approvals": [dict(a) for a in item.approvals],
        "pr_opened_at": item.pr_opened_at,
        "finished_at": item.finished_at,
    }


def work_item_from_dict(d: dict[str, Any]) -> WorkItem:
    return WorkItem(
        id=str(d["id"]),
        repo=str(d.get("repo") or ""),
        slug=str(d.get("slug") or ""),
        branch=str(d.get("branch") or ""),
        stages={name: _stage_from_dict(st) for name, st in (d.get("stages") or {}).items()},
        pr_url=d.get("pr_url"),
        version=int(d.get("version") or 0),
        created_at=float(d.get("created_at") or 0.0),
        updated_at=float(d.get("updated_at") or 0.0),
        plan_approved_by=d.get("plan_approved_by"),
        autopilot=bool(d.get("autopilot")),
        approvals=[dict(a) for a in d.get("approvals") or []],
        pr_opened_at=d.get("pr_opened_at"),
        finished_at=d.get("finished_at"),
    )
