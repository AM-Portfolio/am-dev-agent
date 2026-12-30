"""dev_agent_* FastMCP tools — thin wrappers over WorkIntake / session services.

Do NOT use `from __future__ import annotations` here.
"""

import asyncio
import re
import time
from typing import Any, Optional

from am_dev_agent.adapters.intake.models import WorkRequest
from am_dev_agent.features.backends import service as backends_service
from am_dev_agent.features.metrics import service as metrics_service
from am_dev_agent.features.sessions import service as sessions_service
from am_dev_agent.mcp.base import get_deps, mcp
from am_dev_agent.shared.errors import BadRequestError, NotFoundError


@mcp.tool(name="dev_agent_health")
def dev_agent_health() -> dict[str, Any]:
    return {"status": "ok", "service": "am-dev-agent", "ingress": "mcp"}


@mcp.tool(name="dev_agent_list_backends")
def dev_agent_list_backends() -> dict[str, Any]:
    deps = get_deps()
    return {
        "items": backends_service.list_backends(deps.coding),
        "note": "skills+rules sync; MCP Hub only for coding CLI tools; Vault secrets",
    }


@mcp.tool(name="dev_agent_start_session")
def dev_agent_start_session(
    backend: str,
    task: str,
    repo: Optional[str] = None,
    requester: Optional[str] = None,
    autonomy: Optional[str] = None,
    phase: Optional[str] = None,
    wait_timeout_sec: Optional[int] = None,
    priority: int = 0,
    idempotency_key: Optional[str] = None,
    external_ref: Optional[str] = None,
    base_sha: Optional[str] = None,
    no_push: bool = False,
    slug: Optional[str] = None,
) -> dict[str, Any]:
    """`base_sha`: full commit id the branch starts from. `no_push`: keep the branch in the worker."""
    if base_sha and not re.fullmatch(r"[0-9a-f]{40}", base_sha):
        return {"ok": False, "error": "base_sha must be a full commit id"}
    deps = get_deps()
    req = WorkRequest(
        source="mcp",
        backend=(backend or "").strip(),
        task=task or "",
        requester=(requester or "mcp:anonymous").strip() or "mcp:anonymous",
        repo=repo,
        host_launchers=False,
        autonomy=autonomy,
        phase=phase,
        wait_timeout_sec=wait_timeout_sec,
        priority=max(0, int(priority or 0)),
        idempotency_key=(idempotency_key or "").strip() or None,
        external_ref=external_ref,
        base_commit=base_sha or None,
        slug=(slug or "").strip() or None,
        no_push=bool(no_push),
    )
    try:
        result = deps.intake.accept(req)
    except BadRequestError as exc:
        return {"ok": False, "error": str(exc)}
    except NotFoundError as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "sessionId": result.session_id,
        "status": result.status,
        "reused": result.reused,
        "item": result.item,
        "queue": result.queue,
        "source": "mcp",
    }


@mcp.tool(name="dev_agent_list_sessions")
def dev_agent_list_sessions(limit: int = 50) -> dict[str, Any]:
    deps = get_deps()
    items = [
        {
            "sessionId": s.id,
            "backend": s.backend,
            "status": s.status,
            "repo": s.repo,
            "task": s.task,
            "mergeState": s.merge_state,
        }
        for s in sessions_service.list_sessions(
            deps.coding, limit=max(1, min(200, int(limit or 50)))
        )
    ]
    return {"items": items}


@mcp.tool(name="dev_agent_get_session")
def dev_agent_get_session(session_id: str) -> dict[str, Any]:
    deps = get_deps()
    try:
        session = sessions_service.get(deps.coding, session_id)
    except NotFoundError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "item": session.to_dict()}


@mcp.tool(name="dev_agent_cancel_session")
def dev_agent_cancel_session(session_id: str) -> dict[str, Any]:
    deps = get_deps()
    try:
        session = sessions_service.cancel(deps.coding, session_id)
    except NotFoundError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "item": session.to_dict()}


@mcp.tool(name="dev_agent_session_events")
def dev_agent_session_events(session_id: str, after: int = 0) -> dict[str, Any]:
    deps = get_deps()
    try:
        rows = sessions_service.events(
            deps.coding, session_id, after=max(0, int(after or 0))
        )
    except NotFoundError as exc:
        return {"ok": False, "error": str(exc)}
    return {
        "ok": True,
        "sessionId": session_id,
        "after": after,
        "items": rows,
    }


@mcp.tool(name="dev_agent_ownership")
def dev_agent_ownership(repo: Optional[str] = None) -> dict[str, Any]:
    deps = get_deps()
    sessions = deps.coding.list_sessions(limit=200)
    if repo:
        sessions = [s for s in sessions if s.repo == repo]
    items = [
        {
            "sessionId": s.id,
            "repo": s.repo,
            "backend": s.backend,
            "status": s.status,
            "mergeState": s.merge_state,
            "task": s.task,
            "branch": s.branch,
        }
        for s in sessions
    ]
    return {
        "items": items,
        "queue": deps.coding.spawn_queue.stats(),
        "admittedBySource": deps.intake.source_counts(),
        "policy": {
            "mergeAuthority": "human-only",
            "ingress": ["api", "webhook", "temporal", "mcp"],
            "mcp": "hub-only-for-coding-cli-tools",
        },
    }


@mcp.tool(name="dev_agent_answer")
def dev_agent_answer(
    session_id: str,
    choice: Optional[str] = None,
    use_recommended: bool = False,
) -> dict[str, Any]:
    deps = get_deps()
    try:
        session = sessions_service.answer(
            deps.coding,
            session_id,
            choice=choice,
            use_recommended=bool(use_recommended),
        )
    except NotFoundError as exc:
        return {"ok": False, "error": str(exc)}
    except BadRequestError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "item": session.to_dict()}


@mcp.tool(name="dev_agent_approve_session")
def dev_agent_approve_session(session_id: str) -> dict[str, Any]:
    """Approve a paused/awaiting_approval session (e.g. from CI failure) to run."""
    deps = get_deps()
    try:
        current = deps.coding.get_session(session_id)
        if current is not None and deps.coding.awaiting_design(current) is not None:
            return {
                "ok": False,
                "error": "design approval needs a person: approve in Jarvis or the API as an approver, not through MCP",
            }
        session = deps.coding.resume_session(session_id)
    except (NotFoundError, BadRequestError) as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    deps.coding.temporal.record_stage(
        session.work_id or session.id,
        stage="approval",
        status="approved",
        detail="via=mcp",
    )
    return {"ok": True, "item": session.to_dict()}


@mcp.tool(name="dev_agent_daily_metrics")
async def dev_agent_daily_metrics(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    repo: Optional[str] = None,
    include_eval: bool = False,
) -> dict[str, Any]:
    """Daily run and work numbers. Dates are YYYY-MM-DD in IST, default today, at most 90 days."""
    try:
        result = await asyncio.to_thread(  # it reads all history: keep the loop free
            metrics_service.daily,
            get_deps().coding,
            date_from=date_from,
            date_to=date_to,
            repo=repo,
            include_eval=bool(include_eval),
            now=time.time(),
        )
    except BadRequestError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **result}


@mcp.tool(name="dev_agent_get_controls")
def dev_agent_get_controls() -> dict[str, Any]:
    """Inspect guardrail config (minPriority, maxDailyFeatures, blockedIntervals, paused) & daily usage."""
    return {"ok": True, **get_deps().coding.guardrails.status()}


@mcp.tool(name="dev_agent_update_controls")
def dev_agent_update_controls(
    paused: Optional[bool] = None,
    pause_reason: Optional[str] = None,
    max_daily_features: Optional[int] = None,
    min_priority: Optional[int] = None,
    max_sessions_per_feature: Optional[int] = None,
    max_concurrent_sessions: Optional[int] = None,
    timezone: Optional[str] = None,
    blocked_intervals: Optional[list[Any]] = None,
) -> dict[str, Any]:
    """Update token-saving guardrails (priority threshold, daily feature cap, quiet intervals, pause)."""
    patch: dict[str, Any] = {}
    if paused is not None:
        patch["paused"] = paused
    if pause_reason is not None:
        patch["pauseReason"] = pause_reason
    if max_daily_features is not None:
        patch["maxDailyFeatures"] = max_daily_features
    if min_priority is not None:
        patch["minPriority"] = min_priority
    if max_sessions_per_feature is not None:
        patch["maxSessionsPerFeature"] = max_sessions_per_feature
    if max_concurrent_sessions is not None:
        patch["maxConcurrentSessions"] = max_concurrent_sessions
    if timezone is not None:
        patch["timezone"] = timezone
    if blocked_intervals is not None:
        patch["blockedIntervals"] = blocked_intervals
    try:
        get_deps().coding.guardrails.update_config(patch)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **get_deps().coding.guardrails.status()}
