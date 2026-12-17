"""Health slice."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/api/v1/dev-agent/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "service": "am-dev-agent"}
