"""Temporal coordination — real client when enabled; in-process bypass by default."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from am_dev_agent.shared.config import temporal_enabled
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("temporal")


class TemporalCoordinator(Protocol):
    def start_coding_session(self, session_id: str, payload: dict[str, Any]) -> str: ...

    def signal_base_advanced(self, session_id: str, *, from_session: str) -> None: ...

    def start_merge_prep(self, session_id: str) -> str: ...

    def list_runs(self) -> list[dict[str, Any]]: ...


@dataclass
class InProcessCoordinator:
    """Laptop smoke path when DEV_AGENT_TEMPORAL_ENABLED=0."""

    runs: list[dict[str, Any]] = field(default_factory=list)
    signals: list[dict[str, Any]] = field(default_factory=list)

    def start_coding_session(self, session_id: str, payload: dict[str, Any]) -> str:
        run_id = f"local-coding-{session_id}"
        log.info(
            "in-process start_coding_session session_id=%s backend=%s",
            session_id,
            payload.get("backend"),
        )
        self.runs.append(
            {
                "workflow": "CodingSessionWorkflow",
                "runId": run_id,
                "sessionId": session_id,
                "payload": payload,
                "startedAt": time.time(),
                "mode": "in-process",
            }
        )
        return run_id

    def signal_base_advanced(self, session_id: str, *, from_session: str) -> None:
        log.info(
            "signal base_advanced session_id=%s from_session=%s",
            session_id,
            from_session,
        )
        self.signals.append(
            {
                "signal": "base_advanced",
                "sessionId": session_id,
                "fromSession": from_session,
                "at": time.time(),
            }
        )

    def start_merge_prep(self, session_id: str) -> str:
        run_id = f"local-merge-{session_id}"
        log.info("in-process start_merge_prep session_id=%s", session_id)
        self.runs.append(
            {
                "workflow": "MergePrepWorkflow",
                "runId": run_id,
                "sessionId": session_id,
                "startedAt": time.time(),
                "mode": "in-process",
            }
        )
        return run_id

    def list_runs(self) -> list[dict[str, Any]]:
        return list(self.runs)


@dataclass
class TemporalSdkCoordinator:
    """Placeholder wired when Temporal is enabled; falls back if SDK missing."""

    inner: InProcessCoordinator = field(default_factory=InProcessCoordinator)
    note: str = "temporalio not installed — using in-process coordinator"

    def start_coding_session(self, session_id: str, payload: dict[str, Any]) -> str:
        return self.inner.start_coding_session(session_id, payload)

    def signal_base_advanced(self, session_id: str, *, from_session: str) -> None:
        self.inner.signal_base_advanced(session_id, from_session=from_session)

    def start_merge_prep(self, session_id: str) -> str:
        return self.inner.start_merge_prep(session_id)

    def list_runs(self) -> list[dict[str, Any]]:
        rows = self.inner.list_runs()
        for r in rows:
            r["temporalEnabled"] = True
            r["note"] = self.note
        return rows


def build_coordinator() -> TemporalCoordinator:
    if not temporal_enabled():
        log.info("temporal coordinator=in-process (TEMPORAL_ENABLED off)")
        return InProcessCoordinator()
    try:
        import temporalio  # noqa: F401
    except ImportError:
        log.warning("temporal enabled but temporalio missing — using stub")
        return TemporalSdkCoordinator(
            note="TEMPORAL_ENABLED but temporalio missing — in-process stub only"
        )
    # API process is not the worker. Start: python -m am_dev_agent.worker
    log.info("temporal coordinator=sdk bridge (run worker for real drain)")
    return TemporalSdkCoordinator(
        note="SDK present — run `python -m am_dev_agent.worker` for real drain; "
        "API coordinator remains a bridge/stub until worker is up"
    )
