"""Temporal workflow definitions (deterministic). Activities are registered by the worker.

When DEV_AGENT_TEMPORAL_ENABLED=0 the API uses InProcessCoordinator instead.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class CodingSessionInput:
    session_id: str
    repo: str
    backend: str
    task: str


@dataclass
class MergePrepInput:
    session_id: str


# Lightweight stand-ins so the package imports without temporalio installed.
# Real @workflow.defn wrappers attach when the worker process starts with SDK.


def coding_session_steps() -> list[str]:
    return [
        "lease",
        "worktree",
        "run",
        "track",
        "qa_hook",
        "merge_queue",
        "await_human",
    ]


def merge_prep_steps() -> list[str]:
    return ["overlap_check", "open_pr", "wait_peers", "rebase_advise"]


def describe() -> dict[str, Any]:
    return {
        "queue": "dev-agent-coord",
        "workflows": {
            "CodingSessionWorkflow": coding_session_steps(),
            "MergePrepWorkflow": merge_prep_steps(),
        },
        "signals": ["base_advanced"],
        "mergeAuthority": "human-only",
    }
