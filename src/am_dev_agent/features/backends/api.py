"""Backends slice API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from am_dev_agent.features.backends import service
from am_dev_agent.shared.auth import UserContext, require_read
from am_dev_agent.shared.deps import AppDeps

router = APIRouter(tags=["backends"])


def _deps(request: Request) -> AppDeps:
    return request.app.state.deps


@router.get("/api/v1/dev-agent/backends")
def backends(
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    return {
        "items": service.list_backends(_deps(request).coding),
        "userId": _user.user_id,
        "note": "skills+rules sync; MCP Hub only; Vault secrets; local-first",
    }
