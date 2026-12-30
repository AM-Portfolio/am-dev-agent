"""Orchestrates WorkItem lifecycle: get-or-create, advance on finish, retrigger, skip."""

from __future__ import annotations

import copy
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from am_dev_agent.adapters.work_store.port import WorkItemStorePort
from am_dev_agent.adapters.workflow.engine import WorkflowEngine, is_human
from am_dev_agent.adapters.workflow.model import (
    FINISHED,
    Action,
    Evidence,
    Failure,
    Launch,
    Stage,
    StageState,
    WorkItem,
)
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.shared.errors import BadRequestError, ConflictError, NotFoundError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("workflow.service")

VALID_STAGES: frozenset[str] = frozenset({"plan", "implement", "test", "review", "pr", "deploy"})
_CAS_TRIES = 4


def get_or_create_work_item(
    store: WorkItemStorePort,
    engine: WorkflowEngine,
    *,
    repo: str,
    slug: str,
    branch: str,
    autopilot: bool = False,
) -> WorkItem:
    existing = store.get_by_key(repo, slug)
    if existing is not None:
        return existing
    item = replace(engine.new_item(repo=repo, slug=slug, branch=branch), autopilot=autopilot)
    try:
        return store.put(item)
    except ConflictError:
        existing = store.get_by_key(repo, slug)
        if existing is not None:
            return existing
        raise


def stage_instruction(stage: Stage, slug: str) -> str:
    if stage == "plan":
        return (
            f"Write docs/{slug}/PLAN.md and docs/{slug}/TODO.md with `- [ ]` task items, "
            "and end with DEV_AGENT_RESULT: {...}. Do not change code yet: "
            "a person approves this design first. In TODO.md list only work the implementing "
            "session can finish itself: no approval, review, deploy or report items."
        )
    if stage == "implement":
        return (
            f"Implement the tasks in docs/{slug}/TODO.md, mark completed items `- [x]`, "
            "and commit your changes on this branch."
        )
    if stage == "test":
        return "Run the test/check suite and fix any failures before committing."
    if stage == "review":
        return "Review the branch diff and end with DEV_AGENT_RESULT: {\"review\": ...}."
    if stage == "pr":
        return "Push the branch and open/link the pull request."
    if stage == "deploy":
        return "Deploy to target environment (`am deploy`) and verify /health 200 OK."
    return ""


def notify_event(kind: str, payload: dict[str, Any]) -> None:
    """Best-effort webhook/log notification when a PR is raised or deploy completes."""
    import os
    import requests

    log.info("notify kind=%s payload=%s", kind, payload)
    url = os.environ.get("DEV_AGENT_NOTIFY_WEBHOOK_URL", "").strip()
    if not url:
        return
    try:
        requests.post(url, json={"kind": kind, **payload}, timeout=5)
    except Exception as exc:  # noqa: BLE001
        log.warning("notify webhook failed kind=%s: %s", kind, exc)


def build_stage_task(
    stage: Stage,
    slug: str,
    *,
    original_task: str = "",
    addendum: str = "",
) -> str:
    base = (original_task or "").strip()
    header = f"{stage} for {slug}: {base}" if base else f"{stage} for {slug}"
    contract = stage_instruction(stage, slug)
    return f"{header}\n\nStage requirements ({stage}): {contract}{addendum}"


def format_failure_addendum(stage: Stage, failures: tuple[Any, ...]) -> str:
    if not failures:
        return ""
    lines = [f"- [{f.code}] {f.message}" for f in failures]
    return (
        f"\n\nPrevious {stage} attempt failed validation:\n"
        + "\n".join(lines)
        + "\nFix these specific issues before finishing."
    )


def _withdrawn(approvals: list[dict]) -> list[dict]:
    """A copy of `approvals` with every open one dated as withdrawn."""
    now = time.time()
    return [a if a["withdrawn_at"] is not None else {**a, "withdrawn_at": now} for a in approvals]


def advance_work_item(
    work_id: str,
    finished_session_id: str,
    *,
    stage: str,
    evidence: Evidence,
    work_store: WorkItemStorePort,
    engine: WorkflowEngine | None = None,
    auto_launch: bool = True,
    launch_stage: Callable[[WorkItem, Launch], Any] | None = None,
) -> Action:
    """Record `evidence` for `finished_session_id` and launch the next stage if ready.

    Idempotent on duplicate completion for the same `finished_session_id`.
    """
    eng = engine or WorkflowEngine(default_specs())
    if stage not in VALID_STAGES:
        raise BadRequestError(f"unknown stage: {stage!r}")
    typed_stage: Stage = stage  # type: ignore[assignment]

    updated: WorkItem | None = None
    for _ in range(_CAS_TRIES):
        item = work_store.get(work_id)
        if item is None:
            raise NotFoundError(f"work item not found: {work_id}")
        cur_state = item.stages.get(typed_stage)
        if cur_state is not None and finished_session_id in cur_state.session_ids:
            # Duplicate finish (e.g. webhook retry or double exit): do not re-launch.
            return eng.next_action(item)
        if cur_state is not None and cur_state.status in FINISHED:
            # A late session for a finished stage must not launch the next one again.
            return eng.next_action(item)
        candidate = eng.record(
            item, typed_stage, evidence, session_id=finished_session_id
        )
        try:
            updated = work_store.put(candidate)
            break
        except ConflictError:
            continue
    if updated is None:
        raise ConflictError(f"work item {work_id} kept changing during advance")

    action = eng.next_action(updated)
    if isinstance(action, Launch):
        if auto_launch and launch_stage is not None:
            launch_stage(updated, action)
    return action


def retrigger_stage(
    work_id: str,
    stage: str,
    *,
    work_store: WorkItemStorePort,
    engine: WorkflowEngine | None = None,
    launch_stage: Callable[[WorkItem, Launch], Any] | None = None,
) -> WorkItem:
    eng = engine or WorkflowEngine(default_specs())
    if stage not in VALID_STAGES:
        raise BadRequestError(f"unknown stage: {stage!r}")
    typed_stage: Stage = stage  # type: ignore[assignment]

    saved: WorkItem | None = None
    for _ in range(_CAS_TRIES):
        item = work_store.get(work_id)
        if item is None:
            raise NotFoundError(f"work item not found: {work_id}")
        cur = item.stages.get(typed_stage)
        if cur is None:
            raise BadRequestError(f"unknown stage: {stage!r}")
        if cur.status not in {"failed", "blocked"}:
            raise BadRequestError(
                f"stage {stage} is {cur.status}; only failed or blocked stages can be retriggered"
            )
        stages = copy.deepcopy(item.stages)
        stages[typed_stage] = StageState(
            status="pending",
            attempts=0,
            failures=[],
            session_ids=list(cur.session_ids),
            required=cur.required,
        )
        candidate = replace(
            item,
            stages=stages,
            updated_at=time.time(),
            # A new plan is a new design: it needs a new approval.
            plan_approved_by=None if typed_stage == "plan" else item.plan_approved_by,
            approvals=_withdrawn(item.approvals) if typed_stage == "plan" else item.approvals,
        )
        try:
            saved = work_store.put(candidate)
            break
        except ConflictError:
            continue
    if saved is None:
        raise ConflictError(f"work item {work_id} kept changing during retrigger")

    action = eng.next_action(saved)
    if isinstance(action, Launch) and action.stage == typed_stage and launch_stage is not None:
        launch_stage(saved, action)
    return saved


def _restore(
    work_store: WorkItemStorePort, work_id: str, change: Callable[[WorkItem], WorkItem]
) -> None:
    for _ in range(_CAS_TRIES):
        item = work_store.get(work_id)
        if item is None:
            return
        try:
            work_store.put(change(item))
            return
        except ConflictError:
            continue
    log.error("work_id=%s could not be restored after a failed launch", work_id)


def approve_plan(
    work_id: str,
    *,
    by: str,
    work_store: WorkItemStorePort,
    engine: WorkflowEngine | None = None,
    launch_stage: Callable[[WorkItem, Launch], Any] | None = None,
    plan_session: str | None = None,
) -> WorkItem:
    """Record a human's design approval and launch implement. Refuses a second approval."""
    eng = engine or WorkflowEngine(default_specs())
    saved: WorkItem | None = None
    for _ in range(_CAS_TRIES):
        item = work_store.get(work_id)
        if item is None:
            raise NotFoundError(f"work item not found: {work_id}")
        plan = item.stages.get("plan")
        if plan_session and plan and plan.session_ids and plan.session_ids[-1] != plan_session:
            raise BadRequestError("the design was replaced since you read it: look at the new one")
        candidate = eng.approve_plan(item, by=by)
        try:
            saved = work_store.put(candidate)
            break
        except ConflictError:
            continue
    if saved is None:
        raise ConflictError(f"work item {work_id} kept changing during approval")
    action = eng.next_action(saved)
    if isinstance(action, Launch) and action.stage == "implement" and launch_stage is not None:
        try:
            launch_stage(saved, action)
        except Exception:
            # Nothing started: take the approval back so the person can approve again.
            _restore(work_store, work_id, lambda it: replace(
                it, plan_approved_by=None, approvals=_withdrawn(it.approvals)))
            raise
    return saved


def request_design_changes(
    work_id: str,
    *,
    by: str,
    feedback: str,
    work_store: WorkItemStorePort,
    engine: WorkflowEngine | None = None,
    launch_stage: Callable[[WorkItem, Launch], Any] | None = None,
) -> WorkItem:
    """Send a waiting design back: the plan stage runs again with `feedback`."""
    eng = engine or WorkflowEngine(default_specs())
    if not is_human(by):
        raise BadRequestError("only a human (by='human:<user>') may ask for design changes")
    feedback = (feedback or "").strip()
    if not feedback:
        raise BadRequestError("say what should change")
    saved: WorkItem | None = None
    for _ in range(_CAS_TRIES):
        item = work_store.get(work_id)
        if item is None:
            raise NotFoundError(f"work item not found: {work_id}")
        if getattr(eng.next_action(item), "reason", "") != "awaiting_approval":
            raise BadRequestError("no design is waiting for approval")
        stages = copy.deepcopy(item.stages)
        cur = stages["plan"]
        stages["plan"] = StageState(session_ids=list(cur.session_ids), required=cur.required)
        try:
            saved = work_store.put(replace(item, stages=stages, updated_at=time.time()))
            break
        except ConflictError:
            continue
    if saved is None:
        raise ConflictError(f"work item {work_id} kept changing during the change request")
    if launch_stage is not None:
        try:
            launch_stage(saved, Launch("plan", (Failure("design_changes", feedback),)))
        except Exception:
            # No new plan session: keep the old design waiting instead of stranding it.
            _restore(work_store, work_id, lambda it: replace(it, stages={**it.stages, "plan": cur}))
            raise
    return saved


def skip_stage(
    work_id: str,
    stage: str,
    *,
    reason: str,
    by: str,
    work_store: WorkItemStorePort,
    engine: WorkflowEngine | None = None,
) -> WorkItem:
    eng = engine or WorkflowEngine(default_specs())
    if stage not in VALID_STAGES:
        raise BadRequestError(f"unknown stage: {stage!r}")
    typed_stage: Stage = stage  # type: ignore[assignment]

    for _ in range(_CAS_TRIES):
        item = work_store.get(work_id)
        if item is None:
            raise NotFoundError(f"work item not found: {work_id}")
        updated = eng.skip(item, typed_stage, reason=reason, by=by)
        try:
            return work_store.put(updated)
        except ConflictError:
            continue
    raise ConflictError(f"work item {work_id} kept changing during skip")


def merge_gate_satisfied(item: WorkItem) -> tuple[bool, str | None]:
    for req in ("test", "review"):
        st = item.stages.get(req)  # type: ignore[arg-type]
        if st is None or st.status not in FINISHED:
            status = st.status if st is not None else "missing"
            return False, f"work item stage {req} is {status}; must be passed or skipped before merge"
    return True, None
