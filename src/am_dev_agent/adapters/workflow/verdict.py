"""The stage verdict a single run earned: the work item only keeps the latest one."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from am_dev_agent.adapters.workflow.model import WorkItem
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("workflow.verdict")


def run_verdict(item: WorkItem | None, stage: str, session_id: str) -> tuple[str, list[str]]:
    """("passed" | "failed", codes) only when this run is the stage's last judged one."""
    state = item.stages.get(stage) if item is not None else None
    if state is None or state.session_ids[-1:] != [session_id] or state.status not in {"passed", "failed"}:
        return "not_judged", []
    return state.status, [f.code for f in state.failures]


def keep_verdict(
    session: Any, *, store: Any, work_store: Any, expect_fields: Mapping[str, Any] | None = None
) -> None:
    """Store the verdict on the finished session. Never raises."""
    try:
        stage = (session.session_policy.phase or "").strip().lower()
        verdict, codes = run_verdict(work_store.get(session.work_id), stage, session.id)
        # Not written: a duplicate or late finish must keep the verdict already stored.
        if verdict != "not_judged":
            store.patch(
                session.id, {"verdict": verdict, "failure_codes": codes},
                expect_fields=expect_fields,
            )
    except Exception:  # noqa: BLE001 - metrics must never break a finished run
        log.warning("verdict not stored session_id=%s", session.id, exc_info=True)
