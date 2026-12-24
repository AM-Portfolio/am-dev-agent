"""Health slice."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from am_dev_agent.shared.config import env

router = APIRouter(tags=["health"])


@router.get("/api/v1/dev-agent/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "am-dev-agent",
        "prMode": (env("DEV_AGENT_PR_MODE", "stub") or "stub").strip().lower(),
    }
