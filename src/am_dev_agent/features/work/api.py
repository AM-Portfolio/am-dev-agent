"""Work item HTTP routes: inspect stages, retrigger failed/blocked, skip/waive."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from am_dev_agent.adapters.coding.runtime import get_live_events
from am_dev_agent.adapters.work_store.codec import work_item_to_dict
from am_dev_agent.adapters.workflow.engine import is_human
from am_dev_agent.adapters.workflow.model import Launch, WorkItem
from am_dev_agent.adapters.workflow.progress import build_progress, design_snapshot, work_sessions
from am_dev_agent.adapters.workflow.service import (
    format_failure_addendum,
    request_design_changes,
    retrigger_stage,
    skip_stage,
)
from am_dev_agent.adapters.workflow.summary import build_summary, render_markdown
from am_dev_agent.features.sessions import service
from am_dev_agent.features.work.stream import work_frames
from am_dev_agent.shared.auth import (
    UserContext,
    caller_identity,
    require_approve,
    require_mutate,
    require_read,
)
from am_dev_agent.shared.deps import AppDeps
from am_dev_agent.shared.errors import (
    BadRequestError,
    ConflictError,
    GuardrailBlockedError,
    NotFoundError,
)

router = APIRouter(tags=["work"])


def _deps(request: Request) -> AppDeps:
    return request.app.state.deps


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, GuardrailBlockedError):
        return HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc))
    if isinstance(exc, NotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, ConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, BadRequestError):
        msg = str(exc)
        code = (
            status.HTTP_403_FORBIDDEN
            if "only a human" in msg
            else status.HTTP_400_BAD_REQUEST
        )
        return HTTPException(status_code=code, detail=msg)
    return HTTPException(status_code=500, detail=str(exc))


class RetriggerBody(BaseModel):
    stage: str = Field(..., min_length=1)


class SkipBody(BaseModel):
    stage: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)


class DesignChangesBody(BaseModel):
    feedback: str = Field(..., min_length=1, max_length=8000)


def _serialize(item: WorkItem) -> dict[str, Any]:
    raw = work_item_to_dict(item)
    return {
        "id": raw["id"],
        "repo": raw["repo"],
        "slug": raw["slug"],
        "branch": raw["branch"],
        "prUrl": raw["pr_url"],
        "version": raw["version"],
        "createdAt": raw["created_at"],
        "updatedAt": raw["updated_at"],
        "stages": {
            name: {
                "status": st["status"],
                "attempts": st["attempts"],
                "failures": st["failures"],
                "sessionIds": st["session_ids"],
                "skipReason": st["skip_reason"],
                "skippedBy": st["skipped_by"],
                "required": st["required"],
            }
            for name, st in raw["stages"].items()
        },
    }


@router.get("/api/v1/dev-agent/work")
def list_or_lookup_work(
    request: Request,
    repo: str | None = Query(default=None),
    slug: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    store = _deps(request).coding.work_store
    if repo is not None and slug is not None:
        item = store.get_by_key(repo, slug)
        if item is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="work item not found")
        return {"item": _serialize(item)}
    items = store.list(limit=limit)
    return {"items": [_serialize(i) for i in items]}


@router.get("/api/v1/dev-agent/work/{work_id}")
def get_work(
    work_id: str,
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    item = _deps(request).coding.work_store.get(work_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="work item not found")
    return {"item": _serialize(item)}


def read_progress(
    coding: Any, work_id: str, ticks: dict[str, tuple[int, Any]] | None = None
) -> dict[str, Any]:
    """`ticks` remembers how far each session's events were read, for a stream."""
    item = coding.work_store.get(work_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="work item not found")
    sessions = work_sessions(item, coding.store, coding.get_session)
    return build_progress(
        item, sessions, coding.workflow_engine, todos=_latest_todos(coding, sessions, {} if ticks is None else ticks)
    )


def _latest_todos(
    coding: Any, sessions: dict[str, Any], ticks: dict[str, tuple[int, Any]]
) -> list[dict[str, Any]] | None:
    """Task ticks from the newest session that reported any. Reads only new events."""
    for session in sorted(sessions.values(), key=lambda s: s.created_at, reverse=True):
        seen, todos = ticks.get(session.id, (0, None))
        for event in service.events(coding, session.id, after=seen):
            seen += 1
            if event.get("type") == "todo":
                todos = event.get("items")
        ticks[session.id] = (seen, todos)
        if todos:
            return todos
    return None


@router.get("/api/v1/dev-agent/work/{work_id}/progress")
def get_progress(
    work_id: str,
    request: Request,
    stream: bool = Query(False),
    _user: UserContext = Depends(require_read),
) -> Any:
    coding = _deps(request).coding
    snapshot = read_progress(coding, work_id)  # 404 before the stream opens
    if not stream:
        return snapshot
    ticks: dict[str, tuple[int, Any]] = {}
    frames = work_frames(
        read_progress=lambda: read_progress(coding, work_id, ticks),
        read_events=lambda sid, after: service.events(coding, sid, after=after),
        live=get_live_events(),
        cursor=request.headers.get("last-event-id", ""),
        disconnected=request.is_disconnected,
    )
    return StreamingResponse(frames, media_type="text/event-stream")


@router.get("/api/v1/dev-agent/work/{work_id}/summary")
def get_summary(
    work_id: str,
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    summary = build_summary(read_progress(_deps(request).coding, work_id))
    return {**summary, "markdown": render_markdown(summary)}


@router.post("/api/v1/dev-agent/work/{work_id}/retrigger")
def retrigger_work_stage(
    work_id: str,
    body: RetriggerBody,
    request: Request,
    user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    coding = _deps(request).coding

    def _launch(item: WorkItem, action: Launch) -> None:
        coding.launch_work_stage(
            item,
            action.stage,
            requester=user.user_id,
            addendum=format_failure_addendum(action.stage, action.failures),
            rerun_asked=is_human(caller_identity(user)),
        )

    try:
        item = retrigger_stage(
            work_id,
            body.stage,
            work_store=coding.work_store,
            launch_stage=_launch,
        )
    except (NotFoundError, BadRequestError, ConflictError, GuardrailBlockedError) as exc:
        raise _http(exc) from exc
    return {"item": _serialize(item)}


@router.post("/api/v1/dev-agent/work/{work_id}/skip")
def skip_work_stage(
    work_id: str,
    body: SkipBody,
    request: Request,
    user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    # Without a plan or implement stage, code is written with no approved design.
    if body.stage in {"plan", "implement"}:
        require_approve(user)
    coding = _deps(request).coding
    try:
        item = skip_stage(
            work_id,
            body.stage,
            reason=body.reason,
            by=caller_identity(user),
            work_store=coding.work_store,
        )
    except (NotFoundError, BadRequestError, ConflictError, GuardrailBlockedError) as exc:
        raise _http(exc) from exc
    return {"item": _serialize(item)}


@router.get("/api/v1/dev-agent/work/{work_id}/design")
def get_design(
    work_id: str,
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    coding = _deps(request).coding
    item = coding.work_store.get(work_id)
    if item is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="work item not found")
    return design_snapshot(item, coding.get_session)


@router.post("/api/v1/dev-agent/work/{work_id}/design/changes")
def change_design(
    work_id: str,
    body: DesignChangesBody,
    request: Request,
    user: UserContext = Depends(require_approve),
) -> dict[str, Any]:
    coding = _deps(request).coding

    def _launch(item: WorkItem, action: Launch) -> None:
        feedback = action.failures[0].message
        coding.launch_work_stage(
            item,
            action.stage,
            requester=user.user_id,
            addendum=(
                f"\n\nThe reviewer asked for changes to the design:\n{feedback}\n"
                "Update PLAN.md and TODO.md."
            ),
            rerun_asked=True,
        )

    try:
        item = request_design_changes(
            work_id,
            by=caller_identity(user),
            feedback=body.feedback,
            work_store=coding.work_store,
            engine=coding.workflow_engine,
            launch_stage=_launch,
        )
    except (NotFoundError, BadRequestError, ConflictError, GuardrailBlockedError) as exc:
        raise _http(exc) from exc
    return {"item": _serialize(item)}
