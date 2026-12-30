"""Daily metrics HTTP route: ids, counts and reason codes, never task text or logs."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from am_dev_agent.features.metrics import service
from am_dev_agent.shared.auth import UserContext, require_read
from am_dev_agent.shared.errors import BadRequestError

router = APIRouter(tags=["metrics"])


@router.get("/api/v1/dev-agent/metrics/daily")
def daily_metrics(
    request: Request,
    date_from: str | None = Query(None, alias="from"),
    date_to: str | None = Query(None, alias="to"),
    repo: str | None = None,
    include: str | None = None,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    try:
        return service.daily(
            request.app.state.deps.coding,
            date_from=date_from,
            date_to=date_to,
            repo=repo,
            include_eval=include == "eval",
            now=time.time(),
        )
    except BadRequestError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
