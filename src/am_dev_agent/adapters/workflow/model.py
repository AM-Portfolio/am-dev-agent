"""Feature-level work item: one item owns plan -> implement -> test -> review -> pr.

Pure data. A stage is "passed" only when code validators say so (see validators.py);
the engine (engine.py) decides what runs next. No I/O here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

Stage = Literal["plan", "implement", "test", "review", "pr", "deploy"]
StageStatus = Literal["pending", "running", "passed", "failed", "skipped", "blocked"]

# Statuses that count as satisfied: the pipeline may move past them.
FINISHED: frozenset[str] = frozenset({"passed", "skipped"})


@dataclass(frozen=True)
class Failure:
    code: str
    message: str


# A failure here ends the stage's attempts at once: another run would fail the same way
# (the CLI itself did not run, for example "Not logged in"), and only adds a pod.
TERMINAL_FAILURE_CODES = frozenset({"cli_failed"})


@dataclass(frozen=True)
class Evidence:
    """Facts gathered (by the caller, with I/O) after a stage session ends."""

    commits_ahead: int
    changed_files: tuple[str, ...]
    todo_open: tuple[str, ...]
    plan_result: dict | None
    review_result: dict | None
    check_exit: int | None
    check_configured: bool
    pr_url: str | None
    deploy_exit: int | None = None
    deploy_configured: bool = False
    deploy_url: str | None = None
    missing_skills: tuple[str, ...] = ()


@dataclass(frozen=True)
class StageSpec:
    name: Stage
    required: bool
    max_attempts: int
    validate: Callable[[Evidence], list[Failure]]


@dataclass
class StageState:
    status: StageStatus = "pending"
    attempts: int = 0
    failures: list[Failure] = field(default_factory=list)
    session_ids: list[str] = field(default_factory=list)
    skip_reason: str | None = None
    skipped_by: str | None = None
    # Copied from the spec (minus new_item(optional=...)) so a stored item keeps
    # its own waiver rules even if the default specs change later.
    required: bool = True


@dataclass
class WorkItem:
    id: str
    repo: str
    slug: str
    branch: str
    stages: dict[Stage, StageState]
    pr_url: str | None
    version: int
    created_at: float
    updated_at: float
    # "human:<user>" who approved the design; None until approved.
    plan_approved_by: str | None = None
    # Set when the work starts; later stages inherit it.
    autopilot: bool = False
    # One {"by", "at", "withdrawn_at"} per design approval. Replaced, never edited in place.
    approvals: list[dict] = field(default_factory=list)
    pr_opened_at: float | None = None
    finished_at: float | None = None  # when the last stage became passed or skipped


@dataclass(frozen=True)
class Launch:
    stage: Stage
    failures: tuple[Failure, ...] = ()


@dataclass(frozen=True)
class Wait:
    stage: Stage
    reason: str = ""


@dataclass(frozen=True)
class Done:
    pass


@dataclass(frozen=True)
class Blocked:
    stage: Stage
    reason: str


Action = Launch | Wait | Done | Blocked
