"""Sessions slice DTOs."""

from __future__ import annotations

from pydantic import BaseModel, Field


class StartCodingSessionBody(BaseModel):
    backend: str = Field(
        ..., description="claude-code|codex|antigravity|openhands|hermes|cursor"
    )
    task: str = Field(..., min_length=1)
    repo: str | None = None
    host_launchers: bool = False
    autonomy: str | None = Field(
        default=None,
        description="ask_always | recommend | autonomous (default from env)",
    )
    phase: str | None = Field(
        default=None,
        description="plan | analysis | implement | review (default implement)",
    )
    wait_timeout_sec: int | None = None
    gates: dict[str, str] | None = None
    skills: dict[str, list[str]] | None = None
    baseSha: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{40}$",
        description="full commit id to start the new branch from",
    )
    noPush: bool = Field(default=False, description="never push the session branch (eval runs)")
    slug: str | None = Field(
        default=None,
        description="work slug -> branch feature/<slug> or fix/<slug> (default: from task)",
    )
    priority: int | None = Field(
        default=None,
        description="100=P0, 50=P1, 0=P2 (default 50 for interactive)",
    )


class SubmitAskBody(BaseModel):
    question: str = Field(..., min_length=1)
    options: list[str] = Field(..., min_length=1)
    recommended: str | None = None
    phase: str | None = None
    skill: str | None = None
    reason: str = ""


class AnswerBody(BaseModel):
    choice: str | None = None
    use_recommended: bool = False
