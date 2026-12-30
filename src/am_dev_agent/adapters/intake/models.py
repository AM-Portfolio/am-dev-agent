"""Canonical work request — shared by API, webhook, and Temporal ingresses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

WorkSource = Literal["api", "webhook", "temporal", "mcp"]


def derive_source(source: str, requester: str, no_push: bool) -> str:
    """The source stored on a run; eval runs are kept apart from real work."""
    return "eval" if requester == "service:evals" or no_push else source


@dataclass(slots=True)
class WorkRequest:
    source: WorkSource
    backend: str
    task: str
    requester: str
    repo: str | None = None
    host_launchers: bool = False
    autonomy: str | None = None
    phase: str | None = None
    wait_timeout_sec: int | None = None
    gates: dict[str, str] | None = None
    skills: dict[str, list[str]] | None = None
    priority: int = 0
    idempotency_key: str | None = None
    callback_url: str | None = None
    external_ref: str | None = None
    slug: str | None = None
    base_commit: str | None = None
    no_push: bool = False
    approver: bool = False  # only an ingress that read a person's token may set it

    def to_meta(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "priority": self.priority,
            "idempotencyKey": self.idempotency_key,
            "callbackUrl": self.callback_url,
            "externalRef": self.external_ref,
        }


@dataclass(slots=True)
class WorkAcceptResult:
    session_id: str
    status: str
    reused: bool = False
    item: dict[str, Any] = field(default_factory=dict)
    queue: dict[str, Any] = field(default_factory=dict)
