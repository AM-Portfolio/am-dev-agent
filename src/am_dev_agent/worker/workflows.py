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
            self._session_id: str = ""
            self._stage: str = "plan"
            self._status: str = "started"
            self._timeline: list[dict[str, str]] = []
            self._base_advanced_from: list[str] = []
            self._done: bool = False

        @workflow.signal(name="base_advanced")
        def base_advanced(self, from_session: str) -> None:
            self._base_advanced_from.append(from_session)
            self._timeline.append(
                {
                    "stage": self._stage,
                    "status": "base_advanced",
                    "detail": from_session,
                    "at": workflow.now().isoformat(),
                }
            )

        @workflow.signal(name="stage_update")
        def stage_update(self, stage: str, status: str, detail: str = "") -> None:
            self._stage = stage
            self._status = status
            self._timeline.append(
                {
                    "stage": stage,
                    "status": status,
                    "detail": detail,
                    "at": workflow.now().isoformat(),
                }
            )
            if status in {"merged", "cancelled"} or (
                stage in {"pr", "workflow"} and status in {"completed", "failed"}
            ):
                self._done = True

        @workflow.query(name="state")
        def state(self) -> dict[str, Any]:
            return {
                "sessionId": self._session_id,
                "currentStage": self._stage,
                "status": self._status,
                "timeline": list(self._timeline),
                "baseAdvancedFrom": list(self._base_advanced_from),
            }

        @workflow.run
        async def run(self, payload: dict[str, Any]) -> dict[str, Any]:
            if isinstance(payload, dict) and payload.get("sessionId"):
                self._session_id = str(payload["sessionId"])
                self._stage = str(payload.get("phase") or "plan")
                self._status = "started"
                self._timeline.append(
                    {
                        "stage": self._stage,
                        "status": "started",
                        "detail": str(payload.get("repo") or ""),
                        "at": workflow.now().isoformat(),
                    }
                )
                if not payload.get("autoComplete"):
                    await workflow.wait_condition(
                        lambda: self._done, timeout=timedelta(hours=24)
                    )
                return {
                    "sessionId": self._session_id,
                    "currentStage": self._stage,
                    "status": self._status,
                    "source": payload.get("source") or "api",
                    "backend": payload.get("backend"),
                    "repo": payload.get("repo"),
                    "timeline": list(self._timeline),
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
