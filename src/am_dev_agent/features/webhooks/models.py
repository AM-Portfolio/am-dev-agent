"""Webhook ingress DTOs."""

from __future__ import annotations

from pydantic import BaseModel, Field


class WebhookWorkBody(BaseModel):
    backend: str = Field(..., min_length=1)
    task: str = Field(..., min_length=1)
    repo: str | None = None
    requester: str | None = None
    autonomy: str | None = None
    phase: str | None = None
    wait_timeout_sec: int | None = None
    gates: dict[str, str] | None = None
    skills: dict[str, list[str]] | None = None
    priority: int = 0
    idempotencyKey: str | None = None
    callbackUrl: str | None = None
    externalRef: str | None = None


class N8nWorkBody(BaseModel):
    """Loose n8n mapping — accepts common field aliases."""

    task: str = Field(..., min_length=1)
    repo: str | None = None
    backend: str = "claude-code"
    priority: int = 0
    requester: str | None = None
    phase: str | None = None
    autonomy: str | None = None
    idempotencyKey: str | None = None
    externalRef: str | None = None
    callbackUrl: str | None = None
