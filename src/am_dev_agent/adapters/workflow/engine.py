"""Workflow engine: pure rules over a WorkItem. No I/O; the clock is injected.

- record(): run the stage's validator on Evidence. Empty failures -> passed; otherwise
  failed and attempts + 1. The same session_id recorded again re-evaluates without
  counting another attempt. A stage already passed/skipped is left unchanged. A stage
  whose earlier stages are not passed/skipped raises BadRequestError.
  The "test" stage with check_configured False is skipped by "system" with reason
  "no check command configured" (counts as satisfied although nominally required).
- next_action(): first stage (pipeline order) not passed/skipped decides the action.
  Implement never launches while the passed plan is unapproved (approve_plan()).
- skip(): needs a non-blank reason and `by`. A required stage may only be waived by a
  human: by == "human" or by starting with "human:" (e.g. "human:alice"). Optional
  stages may be skipped by anyone.

Every method returns a new WorkItem; inputs are never mutated.
"""

from __future__ import annotations

import copy
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import replace

from am_dev_agent.adapters.workflow.model import (
    FINISHED,
    Action,
    Blocked,
    Done,
    Evidence,
    Failure,
    Launch,
    Stage,
    StageSpec,
    StageState,
    TERMINAL_FAILURE_CODES,
    Wait,
    WorkItem,
)
from am_dev_agent.shared.errors import BadRequestError

NO_CHECK_REASON = "no check command configured"
SYSTEM = "system"


def is_human(by: str) -> bool:
    """Waivers of required stages need by == "human" or "human:<user>"."""
    by = (by or "").strip()
    return by == "human" or (by.startswith("human:") and bool(by[len("human:"):].strip()))


def _failure_text(state: StageState) -> str:
    return "; ".join(f"{f.code}: {f.message}" for f in state.failures)


class WorkflowEngine:
    def __init__(self, specs: Sequence[StageSpec], *, now: Callable[[], float] = time.time):
        specs = tuple(specs)
        if not specs:
            raise ValueError("at least one stage spec is required")
        names = [s.name for s in specs]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate stage names: {names}")
        self._specs = specs
        self._by_name = {s.name: s for s in specs}
        self._order = names
        self._now = now

    # -- helpers ---------------------------------------------------------------

    def _spec(self, stage: str) -> StageSpec:
        spec = self._by_name.get(stage)  # type: ignore[call-overload]
        if spec is None:
            raise BadRequestError(f"unknown stage {stage!r}; expected one of {self._order}")
        return spec

    @staticmethod
    def _state(item: WorkItem, stage: Stage) -> StageState:
        return item.stages.get(stage) or StageState()

    def _with_stage(self, item: WorkItem, stage: Stage, state: StageState, **kw) -> WorkItem:
        stages = copy.deepcopy(item.stages)
        stages[stage] = state
        now = self._now()
        out = replace(item, stages=stages, updated_at=now, **kw)
        if item.finished_at is None and not self._finished(item) and self._finished(out):
            out = replace(out, finished_at=now)
        return out

    def _finished(self, item: WorkItem) -> bool:
        return all(self._state(item, name).status in FINISHED for name in self._order)

    def _needs_approval(self, item: WorkItem) -> bool:
        # A plan a human skipped has no design to approve.
        return self._state(item, "plan").status == "passed" and not item.plan_approved_by

    # -- API -------------------------------------------------------------------

    def new_item(
        self, *, repo: str, slug: str, branch: str, optional: frozenset[Stage] = frozenset()
    ) -> WorkItem:
        unknown = set(optional) - set(self._order)
        if unknown:
            raise BadRequestError(f"unknown optional stages: {sorted(unknown)}")
        now = self._now()
        stages: dict[Stage, StageState] = {
            s.name: StageState(required=s.required and s.name not in optional)
            for s in self._specs
        }
        return WorkItem(
            id=f"work-{uuid.uuid4().hex[:12]}", repo=repo, slug=slug, branch=branch,
            stages=stages, pr_url=None, version=0, created_at=now, updated_at=now,
        )

    def next_action(self, item: WorkItem) -> Action:
        for spec in self._specs:
            st = self._state(item, spec.name)
            if st.status in FINISHED:
                continue
            if spec.name == "implement" and st.status != "running" and self._needs_approval(item):
                return Wait(stage="implement", reason="awaiting_approval")
            if st.status == "pending":
                return Launch(stage=spec.name, failures=())
            if st.status == "running":
                return Wait(stage=spec.name)
            if st.status == "failed" and st.attempts < spec.max_attempts:
                return Launch(stage=spec.name, failures=tuple(st.failures))
            if st.status == "failed":
                return Blocked(
                    stage=spec.name,
                    reason=f"attempts exhausted ({st.attempts}/{spec.max_attempts}): "
                    + _failure_text(st),
                )
            reason = f"stage {spec.name} is {st.status}"
            if st.failures:
                reason += ": " + _failure_text(st)
            return Blocked(stage=spec.name, reason=reason)
        return Done()

    def record(self, item: WorkItem, stage: Stage, evidence: Evidence, *, session_id: str) -> WorkItem:
        spec = self._spec(stage)
        if not (session_id or "").strip():
            raise BadRequestError("session_id is required")
        current = self._state(item, stage)
        if current.status in FINISHED:
            return item
        for earlier in self._order[: self._order.index(stage)]:
            if self._state(item, earlier).status not in FINISHED:
                raise BadRequestError(
                    f"cannot record {stage}: earlier stage {earlier} is not passed or skipped"
                )
        if (evidence.pr_url or "").strip() and not item.pr_url and item.pr_opened_at is None:
            item = replace(item, pr_opened_at=self._now())
        state = copy.deepcopy(current)
        seen = session_id in state.session_ids
        if not seen:
            state.session_ids.append(session_id)

        if stage == "test" and not evidence.check_configured and not evidence.missing_skills:
            state.status, state.failures = "skipped", []
            state.skip_reason, state.skipped_by = NO_CHECK_REASON, SYSTEM
            return self._with_stage(item, stage, state)
        if stage == "deploy" and not evidence.deploy_configured and not evidence.missing_skills:
            state.status, state.failures = "skipped", []
            state.skip_reason, state.skipped_by = "no deploy command configured", SYSTEM
            return self._with_stage(item, stage, state)

        failures = list(spec.validate(evidence))
        if evidence.missing_skills:
            names = ", ".join(evidence.missing_skills)
            failures.append(
                Failure("missing_skill", f"load with the Skill tool and follow: {names}")
            )
        if failures:
            state.status, state.failures = "failed", failures
            if not seen:
                terminal = any(f.code in TERMINAL_FAILURE_CODES for f in failures)
                state.attempts = spec.max_attempts if terminal else state.attempts + 1
        else:
            state.status, state.failures = "passed", []
        extra = {"pr_url": evidence.pr_url} if stage == "pr" and not failures else {}
        return self._with_stage(item, stage, state, **extra)

    def approve_plan(self, item: WorkItem, *, by: str) -> WorkItem:
        by = (by or "").strip()
        if not is_human(by):
            raise BadRequestError("only a human (by='human:<user>') may approve a design")
        plan = self._state(item, "plan")
        if plan.status != "passed":
            raise BadRequestError(f"there is no design to approve: stage plan is {plan.status}")
        if item.plan_approved_by:
            raise BadRequestError(f"the design is already approved by {item.plan_approved_by}")
        now = self._now()
        approvals = [*item.approvals, {"by": by, "at": now, "withdrawn_at": None}]
        return replace(item, plan_approved_by=by, approvals=approvals, updated_at=now)

    def skip(self, item: WorkItem, stage: Stage, *, reason: str, by: str) -> WorkItem:
        self._spec(stage)
        reason, by = (reason or "").strip(), (by or "").strip()
        if not reason:
            raise BadRequestError("a skip needs a reason")
        if not by:
            raise BadRequestError("a skip needs `by` (who is skipping)")
        current = self._state(item, stage)
        if current.status in FINISHED:
            raise BadRequestError(f"stage {stage} is already {current.status}")
        if current.required and not is_human(by):
            raise BadRequestError(
                f"stage {stage} is required; only a human (by='human:<user>') may waive it"
            )
        state = copy.deepcopy(current)
        state.status, state.skip_reason, state.skipped_by = "skipped", reason, by
        return self._with_stage(item, stage, state)
