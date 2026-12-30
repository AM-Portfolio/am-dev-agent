"""Upload and read laptop agent usage. The owner is always the caller's login."""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from am_dev_agent.shared.auth import (
    UserContext,
    caller_identity,
    require_mutate,
    require_read,
)

router = APIRouter(tags=["usage"])

MAX_DAYS = 92
_ADMIN = {"jarvis-admin", "am-admin"}
_Count = Field(0, ge=0, le=10**15)


class UsageRow(BaseModel):
    agent: Literal["claude-code", "antigravity", "codex", "gemini-cli"]
    model: str = Field(..., min_length=1, max_length=100)
    day: date
    calls: int = _Count
    input_tokens: int = _Count
    cache_read_tokens: int = _Count
    cache_write_tokens: int = _Count
    output_tokens: int = _Count


class UsageUpload(BaseModel):
    machine: str = Field(..., min_length=1, max_length=60)
    rows: list[UsageRow] = Field(..., max_length=5000)


@router.put("/api/v1/dev-agent/usage")
def upload(
    body: UsageUpload, request: Request, user: UserContext = Depends(require_mutate)
) -> dict[str, Any]:
    rows = [r.model_dump() for r in body.rows]
    request.app.state.usage.upsert(caller_identity(user), body.machine, rows)
    return {"rows": len(rows)}


@router.get("/api/v1/dev-agent/usage")
def read(
    request: Request,
    start: date = Query(..., alias="from"),
    end: date = Query(..., alias="to"),
    user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    if not 0 <= (end - start).days < MAX_DAYS:
        raise HTTPException(400, f"choose a period of 1 to {MAX_DAYS} days")
    owner = None if set(user.roles) & _ADMIN else caller_identity(user)
    return {"items": request.app.state.usage.list(start, end, owner=owner)}
