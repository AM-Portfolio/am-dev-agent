"""Token-cost & safety guardrail control endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from am_dev_agent.shared.auth import UserContext, require_mutate, require_read
from am_dev_agent.shared.deps import AppDeps
from am_dev_agent.shared.logging_setup import get_logger

router = APIRouter(tags=["controls"])
log = get_logger("controls.api")


def _deps(request: Request) -> AppDeps:
    return request.app.state.deps


class UpdateControlsBody(BaseModel):
    paused: bool | None = None
    pauseReason: str | None = None
    maxDailyFeatures: int | None = Field(default=None, ge=0)
    minPriority: int | None = Field(default=None, ge=0)
    maxSessionsPerFeature: int | None = Field(default=None, ge=0)
    maxConcurrentSessions: int | None = Field(default=None, ge=0)
    timezone: str | None = None
    blockedIntervals: list[str | dict[str, Any]] | None = None


class PauseBody(BaseModel):
    reason: str | None = None


@router.get("/api/v1/dev-agent/controls")
def get_controls(
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    """Return current guardrail config, today's feature usage, and live allow/block status."""
    snapshot = _deps(request).coding.guardrails.status()
    return {**snapshot, "userId": _user.user_id}


@router.put("/api/v1/dev-agent/controls")
@router.patch("/api/v1/dev-agent/controls")
def update_controls(
    body: UpdateControlsBody,
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    """Update priority threshold, daily feature cap, quiet intervals, or pause state."""
    patch = body.model_dump(exclude_unset=True)
    guardrails = _deps(request).coding.guardrails
    try:
        guardrails.update_config(patch)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    snapshot = guardrails.status()
    log.info("controls updated by=%s config=%s", _user.user_id, snapshot["config"])
    return {**snapshot, "updatedBy": _user.user_id}


@router.post("/api/v1/dev-agent/controls/pause")
def pause_controls(
    request: Request,
    body: PauseBody | None = None,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    """Emergency stop: pause all coding agent launches and worker dispatches."""
    guardrails = _deps(request).coding.guardrails
    guardrails.pause(body.reason if body else None)
    snapshot = guardrails.status()
    log.warning("controls PAUSED by=%s reason=%s", _user.user_id, snapshot["config"]["pauseReason"])
    return {**snapshot, "updatedBy": _user.user_id}


@router.post("/api/v1/dev-agent/controls/resume")
def resume_controls(
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    """Clear manual pause on coding agent launches and dispatches."""
    guardrails = _deps(request).coding.guardrails
    guardrails.resume()
    snapshot = guardrails.status()
    log.info("controls RESUMED by=%s", _user.user_id)
    return {**snapshot, "updatedBy": _user.user_id}


@router.post("/api/v1/dev-agent/controls/reset-daily")
def reset_daily_controls(
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    """Reset today's counted feature budget."""
    guardrails = _deps(request).coding.guardrails
    cleared = guardrails.reset_daily()
    log.info("controls daily counter reset by=%s cleared=%s", _user.user_id, cleared)
    return {**cleared, **guardrails.status(), "updatedBy": _user.user_id}
