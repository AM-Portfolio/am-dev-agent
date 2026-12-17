"""Merge queue — human merge only."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from am_dev_agent.shared.auth import UserContext, require_mutate, require_read
from am_dev_agent.shared.deps import AppDeps
from am_dev_agent.shared.errors import BadRequestError, NotFoundError
from am_dev_agent.shared.logging_setup import get_logger

router = APIRouter(tags=["merge"])
log = get_logger("merge.api")


def _deps(request: Request) -> AppDeps:
    return request.app.state.deps


class MergeEnqueueBody(BaseModel):
    session_id: str = Field(..., min_length=1)


class HumanMergedBody(BaseModel):
    confirmed: bool = False


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, NotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, BadRequestError):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


@router.post("/api/v1/dev-agent/merge-queue")
def enqueue_merge(
    body: MergeEnqueueBody,
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    deps = _deps(request)
    log.info("api merge-queue enqueue session_id=%s", body.session_id)
    try:
        session = deps.merge.enqueue(body.session_id)
        deps.coding.temporal.start_merge_prep(session.id)
    except (NotFoundError, BadRequestError) as exc:
        log.warning("api merge-queue enqueue failed session_id=%s: %s", body.session_id, exc)
        raise _http(exc) from exc
    log.info(
        "api merge-queue enqueue ok session_id=%s merge_state=%s pr_url=%s",
        session.id,
        session.merge_state,
        session.pr_url or "-",
    )
    return {
        "item": session.to_dict(),
        "note": "human merge only — agent never calls gh pr merge",
        "overlaps": deps.merge.overlap_vs_peers(session),
    }


@router.get("/api/v1/dev-agent/merge-queue/{session_id}")
def merge_status(
    session_id: str,
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    session = _deps(request).coding.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
    return {
        "item": session.to_dict(),
        "overlaps": _deps(request).merge.overlap_vs_peers(session),
    }


@router.post("/api/v1/dev-agent/merge-queue/{session_id}/human-merged")
def human_merged(
    session_id: str,
    request: Request,
    body: HumanMergedBody | None = None,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    deps = _deps(request)
    confirmed = bool(body.confirmed) if body else False
    log.info(
        "api human-merged session_id=%s confirmed=%s",
        session_id,
        confirmed,
    )
    try:
        session = deps.merge.mark_human_merged(session_id, confirmed=confirmed)
    except (NotFoundError, BadRequestError) as exc:
        log.warning("api human-merged failed session_id=%s: %s", session_id, exc)
        raise _http(exc) from exc
    return {"item": session.to_dict()}


@router.post("/api/v1/dev-agent/sessions/{session_id}/rebase")
def rebase_session(
    session_id: str,
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    deps = _deps(request)
    log.info("api rebase session_id=%s", session_id)
    try:
        session = deps.merge.rebase_session(session_id)
    except (NotFoundError, BadRequestError) as exc:
        log.warning("api rebase failed session_id=%s: %s", session_id, exc)
        raise _http(exc) from exc
    return {"item": session.to_dict()}
