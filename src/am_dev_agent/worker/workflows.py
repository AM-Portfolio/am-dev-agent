"""Temporal workflow *definitions* (real worker process entry).

When DEV_AGENT_TEMPORAL_ENABLED=1 and temporalio is installed, `am_dev_agent.worker`
can run these. Until a worker process is up, the API coordinator remains in-process
and must not claim Temporal is fully enabled.
"""

from __future__ import annotations

from typing import Any

WORKFLOW_NAMES = (
    "CodingSessionWorkflow",
    "MergePrepWorkflow",
    "SpawnDrainWorkflow",
)


def coding_session_steps() -> list[str]:
    return [
        "AcceptWorkActivity",  # same WorkIntake as API/webhook
        "acquire_repo_lease",
        "ensure_worktree",
        "spawn_cli",
        "stream_events",
        "await_coding_done",
        "release_on_cancel",
    ]


def merge_prep_steps() -> list[str]:
    return [
        "review_gate",
        "required_checks",
        "open_pr",
        "await_human_merged",
        "cleanup_worktree",
        "signal_peers_rebase",
    ]


def spawn_drain_steps() -> list[str]:
    return [
        "read_global_fifo",
        "respect_global_parallel",
        "respect_repo_parallel",
        "dequeue_and_spawn",
    ]


def describe() -> dict[str, Any]:
    return {
        "workflows": list(WORKFLOW_NAMES),
        "codingSession": coding_session_steps(),
        "mergePrep": merge_prep_steps(),
        "spawnDrain": spawn_drain_steps(),
        "ingress": ["api", "webhook", "temporal", "mcp"],
        "note": (
            "Temporal is one ingress + drain worker — not the only entry. "
            "API, signed webhooks, and /mcp FastMCP call the same WorkIntake. "
            "Run `python -m am_dev_agent.worker` when TEMPORAL_ENABLED=1."
        ),
    }


try:
    from datetime import timedelta

    from temporalio import workflow

    @workflow.defn(name="CodingSessionWorkflow")
    class CodingSessionWorkflow:
        def __init__(self) -> None:
            self._base_advanced_from: list[str] = []

        @workflow.signal(name="base_advanced")
        def base_advanced(self, from_session: str) -> None:
            self._base_advanced_from.append(from_session)

        @workflow.run
        async def run(self, payload: dict[str, Any]) -> dict[str, Any]:
            if isinstance(payload, dict) and payload.get("sessionId"):
                return {
                    "sessionId": payload["sessionId"],
                    "status": "tracked",
                    "source": payload.get("source") or "api",
                    "backend": payload.get("backend"),
                    "repo": payload.get("repo"),
                    "baseAdvancedFrom": list(self._base_advanced_from),
                }
            # Direct Temporal ingress: AcceptWorkActivity -> WorkIntake (same as API/webhook)
            result = await workflow.execute_activity(
                "AcceptWorkActivity",
                payload,
                start_to_close_timeout=timedelta(seconds=120),
            )
            return {
                "sessionId": result.get("sessionId") if isinstance(result, dict) else None,
                "status": "accepted",
                "source": "temporal",
                "intake": result,
            }

    @workflow.defn(name="MergePrepWorkflow")
    class MergePrepWorkflow:
        @workflow.run
        async def run(self, session_id: str) -> dict[str, Any]:
            return {"sessionId": session_id, "status": "merge_prep"}

    @workflow.defn(name="SpawnDrainWorkflow")
    class SpawnDrainWorkflow:
        @workflow.run
        async def run(self) -> dict[str, Any]:
            return {"status": "drain_tick"}

except ImportError:
    CodingSessionWorkflow = None  # type: ignore[misc, assignment]
    MergePrepWorkflow = None  # type: ignore[misc, assignment]
    SpawnDrainWorkflow = None  # type: ignore[misc, assignment]
