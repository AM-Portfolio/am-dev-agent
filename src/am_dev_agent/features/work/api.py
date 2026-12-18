"""Work item HTTP routes: inspect stages, retrigger failed/blocked, skip/waive."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from am_dev_agent.adapters.work_store.codec import work_item_to_dict
from am_dev_agent.adapters.workflow.model import Launch, WorkItem
from am_dev_agent.adapters.workflow.service import (
    format_failure_addendum,
    retrigger_stage,
    skip_stage,
)
from am_dev_agent.shared.auth import UserContext, require_mutate, require_read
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


def _caller_identity(user: UserContext) -> str:
    uid = (user.user_id or "").strip()
    lower = uid.lower()
    if lower == "system" or lower.startswith(("agent", "bot", "svc:", "service:")):
        return uid
    if lower.startswith("human:"):
        return uid
    return f"human:{uid}"


class RetriggerBody(BaseModel):
    stage: str = Field(..., min_length=1)


class SkipBody(BaseModel):
    stage: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)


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
    coding = _deps(request).coding
    try:
        item = skip_stage(
            work_id,
            body.stage,
            reason=body.reason,
            by=_caller_identity(user),
            work_store=coding.work_store,
        )
    except (NotFoundError, BadRequestError, ConflictError, GuardrailBlockedError) as exc:
        raise _http(exc) from exc
    return {"item": _serialize(item)}
