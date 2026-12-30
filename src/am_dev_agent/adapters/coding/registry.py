"""Coding backend registry + session coordination (lease / worktree / temporal)."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from am_dev_agent.adapters.coding import tracing
from am_dev_agent.adapters.session_policy.stops import ASK_INSTRUCTION, can_autopilot
from am_dev_agent.adapters.session_policy.required_skills import (
    gate_enabled,
    missing_after,
    required_for,
    unproven_allowed,
)
from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
from am_dev_agent.adapters.coding.antigravity import AntigravityAdapter
from am_dev_agent.adapters.coding.base import CodingBackendAdapter, CodingSession
from am_dev_agent.adapters.coding.claude_code import ClaudeCodeAdapter
from am_dev_agent.adapters.coding.codex import CodexAdapter
from am_dev_agent.adapters.coding.cursor import CursorAdapter
from am_dev_agent.adapters.coding.hermes import HermesAdapter
from am_dev_agent.adapters.coding.openhands import OpenHandsAdapter
from am_dev_agent.adapters.coding.checkpoint import build_handoff, read_checkpoint, wip_commit
from am_dev_agent.adapters.coding.write_scope import (
    REFUSED,
    docs_push_sha,
    limited_to_docs,
    local_git,
    off_branch_note,
    past_design,
)
from am_dev_agent.adapters.coding.op_marker import op_live, op_note
from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.coding.session_fields import delta, draft
from am_dev_agent.adapters.coding.runtime import (
    CodingRuntime,
    append_event,
    get_runtime,
    pause_session,
    read_events,
)
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.git_worktree.naming import (
    branch_for,
    derive_slug,
    kind_for,
)
from am_dev_agent.adapters.guardrails.service import GuardrailService, resolve_feature_key
from am_dev_agent.adapters.queue.factory import build_spawn_queue
from am_dev_agent.adapters.queue.port import SpawnQueuePort
from am_dev_agent.adapters.repo_lease.factory import build_repo_lease
from am_dev_agent.adapters.repo_lease.memory import RepoLeasePort
from am_dev_agent.adapters.research_cache.filesystem import (
    FilesystemResearchCache,
    ResearchCache,
)
from am_dev_agent.adapters.research_cache.seeder import SessionContextSeeder
from am_dev_agent.adapters.session_policy.policy import (
    PendingPrompt,
    default_session_policy,
    resolve_ask,
)
from am_dev_agent.adapters.session_policy.catalog import list_available_skills
from am_dev_agent.adapters.session_policy.profiles import load_profiles
from am_dev_agent.adapters.session_policy.prompt_files import load_prompt
from am_dev_agent.adapters.session_policy.skill_router import suggest_skills
from am_dev_agent.adapters.session_store.factory import build_session_store
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.session_store.port import SessionStorePort
from am_dev_agent.adapters.temporal.coordinator import (
    TemporalCoordinator,
    build_coordinator,
)
from am_dev_agent.adapters.work_store.factory import build_work_store
from am_dev_agent.adapters.work_store.port import WorkItemStorePort
from am_dev_agent.adapters.workflow.engine import WorkflowEngine
from am_dev_agent.adapters.workflow.evidence import collect_evidence, read_design
from am_dev_agent.adapters.workflow.model import (
    FINISHED,
    Action,
    Done,
    Evidence,
    Launch,
    Stage,
    WorkItem,
)
from am_dev_agent.adapters.workflow.service import (
    VALID_STAGES,
    advance_work_item,
    approve_plan,
    build_stage_task,
    format_failure_addendum,
    get_or_create_work_item,
    stage_instruction,
)
from am_dev_agent.adapters.workflow.stages import default_specs
from am_dev_agent.adapters.workflow.verdict import keep_verdict
from am_dev_agent.shared.config import (
    ask_wait_timeout_sec,
    catalog_policy,
    coding_dry_run,
    default_autonomy,
    backend_enabled,
    enabled_backends,
    execution_mode,
    hub_sse_url,
    max_auto_resumes,
)
from am_dev_agent.adapters.session_store.codec import session_to_dict
from am_dev_agent.shared.errors import BadRequestError, ConflictError, GuardrailBlockedError, NotFoundError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("coding.registry")

# Sessions that still own a working directory; finished ones hand the worktree on.
_LIVE_STATUSES = frozenset({"queued", "running", "waiting_for_user", "paused"})
_WAITING = frozenset({"waiting_for_user"})
_WORKER_ALIVE = frozenset({"running", "waiting_for_user"})  # remote: a worker pod owns these
_CANCEL_TRIES = 3
# Phases a caller may name without an approved design; every other one needs it.
_NO_DESIGN_PHASES = frozenset({"plan", "analysis", "review"})
_DESIGN_FIRST_NOTE = "no approved design: the {phase} request runs as plan first"


def _asked(task: str) -> str:
    """The caller's own words, without the stage instructions added to them."""
    return task.split("\n\nStage requirements (", 1)[0].strip()


def _decide(session: CodingSession, *, stage: str, question: str, options: list[str],
            pick: str, reason: str, how: str) -> None:
    """Add one record to the session's decision log."""
    session.decisions = [*session.decisions, {
        "at": time.time(), "stage": stage, "question": question, "options": list(options),
        "pick": pick, "reason": reason, "suggestedBy": session.backend, "how": how,
    }]


class CodingBackendRegistry:
    def __init__(
        self,
        adapters: list[CodingBackendAdapter] | None = None,
        store: SessionStorePort | MemorySessionStore | None = None,
        lease: RepoLeasePort | None = None,
        worktrees: GitWorktreeManager | None = None,
        tracker: ChangeTracker | None = None,
        temporal: TemporalCoordinator | None = None,
        research_cache: ResearchCache | None = None,
        context_seeder: SessionContextSeeder | None = None,
        runtime: CodingRuntime | None = None,
        spawn_queue: SpawnQueuePort | None = None,
        work_store: WorkItemStorePort | None = None,
        workflow_engine: WorkflowEngine | None = None,
        guardrails: GuardrailService | None = None,
    ) -> None:
        self._store = store or build_session_store()
        self.lease = lease or build_repo_lease()
        self.worktrees = worktrees or GitWorktreeManager()
        self.tracker = tracker or ChangeTracker()
        self.temporal = temporal or build_coordinator()
        self.research_cache = research_cache or FilesystemResearchCache()
        self.context_seeder = context_seeder or SessionContextSeeder(
            self.research_cache
        )
        self.runtime = runtime or get_runtime()
        self.spawn_queue = spawn_queue or build_spawn_queue()
        self.work_store = work_store or build_work_store()
        self.workflow_engine = workflow_engine or WorkflowEngine(default_specs())
        self.guardrails = guardrails or GuardrailService()
        self.runtime.on_ask = self._on_cli_ask
        self.runtime.on_exit = self._on_cli_exit
        self._adapters: dict[str, CodingBackendAdapter] = {}
        for adapter in adapters or [
            ClaudeCodeAdapter(),
            CodexAdapter(),
            AntigravityAdapter(),
            OpenHandsAdapter(),
            HermesAdapter(),
            CursorAdapter(),
        ]:
            self._adapters[adapter.backend_id] = adapter

    def _on_cli_exit(self, session: CodingSession) -> None:
        """Every CLI exit frees its global spawn slot and persists the final state."""
        self.spawn_queue.mark_done(session.id)
        if session.repo:
            self.lease.release(session.repo, session.id)
        if (
            session.worktree_path
            and Path(session.worktree_path).is_dir()
            and session.status not in {"cancelled", "paused"}
        ):
            self._commit_and_push_phase(session)
        self._attach_design(session)
        self._hold_for_answer(session)
        try:
            stored = self._store.put(session)
        except ConflictError:  # cancelled or answered meanwhile: the cost must not be lost
            self._store.patch(session.id, {
                k: getattr(session, k)
                for k in ("cost_usd", "turns", "duration_ms", "cost_partial")
            })
            raise
        if stored.work_id and stored.status not in {"cancelled", "paused"}:
            try:
                self._advance_on_finish(stored)
            finally:  # the stage may be judged even when launching the next one fails
                keep_verdict(stored, store=self._store, work_store=self.work_store)
        tracing.send(stored, stage_passed=tracing.stage_result(stored, self.work_store))

    def _hold_for_answer(self, session: CodingSession) -> None:
        """A run that ended on a question is paused until a person answers."""
        if session.status in {"cancelled", "paused", "failed"}:
            return
        stored = self._store.get(session.id)
        if stored is not None and stored.pending_prompt is not None:
            session.pending_prompt = stored.pending_prompt
            session.status, session.pause_reason = "paused", "awaiting_answer"

    def _attach_design(self, session: CodingSession) -> None:
        """Keep the plan's text on the session: the worktree may not outlive it."""
        if (session.session_policy.phase or "") != "plan" or not session.worktree_path:
            return
        text = read_design(Path(session.worktree_path), session.slug or "")
        if text:
            res = session.result if isinstance(session.result, dict) else {"kind": "plan"}
            session.result = {**res, "design": text}

    def _commit_and_push_phase(self, session: CodingSession) -> None:
        import subprocess

        phase = (session.session_policy.phase or "phase").strip().lower()
        try:
            wip_commit(
                session.worktree_path, f"wip({phase}): session {session.id}",
                **({"docs_only": True} if session.docs_only else {}),
            )
        except Exception as exc:  # noqa: BLE001 - best-effort phase commit
            log.warning("phase commit failed session_id=%s: %s", session.id, exc)
        branch = (session.branch or "").strip()
        if session.no_push or not branch or branch in {"main", "master", "develop"}:
            return
        source = branch
        if session.docs_only:
            run = local_git(str(session.worktree_path))
            note = off_branch_note(run, branch)
            if note:
                session.logs.append(note)
            sha = docs_push_sha(run, branch, session.base_sha)
            if sha is None:
                session.logs.append(REFUSED)
                log.warning("%s session_id=%s", REFUSED, session.id)
                return
            source = f"{sha}:refs/heads/{branch}"
        try:
            subprocess.run(
                ["git", "-C", str(session.worktree_path), "push",
                 *([] if session.docs_only else ["-u"]), "origin", source],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("phase push failed session_id=%s branch=%s: %s", session.id, branch, exc)

    def _advance_on_finish(self, session: CodingSession) -> Action | None:
        stage = (session.session_policy.phase or "").strip().lower()
        if stage not in VALID_STAGES or not session.work_id:
            return None
        res = session.result if isinstance(session.result, dict) else {}
        plan_res = res if res.get("kind") == "plan" else None
        review_res = res if res.get("kind") == "review" else None
        if session.worktree_path and Path(session.worktree_path).is_dir():
            evidence = collect_evidence(
                Path(session.worktree_path),
                base_sha=session.base_sha or "",
                slug=session.slug or "",
                check_command=None,
                plan_result=plan_res,
                review_result=review_res,
                pr_url=session.pr_url,
            )
        else:
            evidence = Evidence(
                commits_ahead=0,
                changed_files=tuple(session.changed_files),
                todo_open=(),
                plan_result=plan_res,
                review_result=review_res,
                check_exit=None,
                check_configured=False,
                pr_url=session.pr_url,
            )
        return self.advance_session_work(session, evidence)

    def advance_session_work(
        self, session: CodingSession, evidence: Evidence
    ) -> Action | None:
        evidence = replace(evidence, missing_skills=missing_after(session))
        if not session.work_id:
            return None
        stage = (session.session_policy.phase or "").strip().lower()
        if stage not in VALID_STAGES:
            return None
        autonomy = (session.session_policy.autonomy or "").strip().lower()
        auto = autonomy != "manual"

        def _launch(item: WorkItem, action: Launch) -> None:
            self.launch_work_stage(
                item,
                action.stage,
                requester=session.requester,
                backend=session.backend,
                addendum=format_failure_addendum(action.stage, action.failures),
            )

        before = self.work_store.get(session.work_id)
        prior = before.stages.get(stage) if before is not None else None
        first_finish = prior is None or session.id not in prior.session_ids

        action = advance_work_item(
            session.work_id,
            session.id,
            stage=stage,
            evidence=evidence,
            work_store=self.work_store,
            engine=self.workflow_engine,
            auto_launch=auto,
            launch_stage=_launch,
        )
        item = self.work_store.get(session.work_id)
        if item is not None:
            st = item.stages.get(stage)
            self.temporal.record_stage(
                session.work_id or session.id,
                stage=stage,
                status=st.status if st is not None else "completed",
                detail=f"session={session.id}",
            )
            if type(action).__name__ == "Done":
                self.temporal.record_stage(
                    session.work_id or session.id,
                    stage="workflow",
                    status="completed",
                    detail=f"work={item.id}",
                )
            elif first_finish and stage == "plan" and getattr(action, "reason", "") == "awaiting_approval":
                from am_dev_agent.adapters import notifications

                notifications.notify_design_waiting(
                    session_id=session.id,
                    work_id=item.id,
                    repo=item.repo,
                    branch=item.branch,
                    slug=item.slug,
                    priority=session.priority,
                    plan_result=evidence.plan_result,
                )
        return action

    def awaiting_design(self, session: CodingSession) -> WorkItem | None:
        """The session's work item, if its design is waiting for a person."""
        item = self.work_store.get(session.work_id) if session.work_id else None
        plan = item.stages.get("plan") if item is not None else None
        # Only the session that wrote the plan stands for the design; a CI or other
        # session sharing the work item keeps its own approve/resume.
        if plan is None or plan.session_ids[-1:] != [session.id]:
            return None
        action = self.workflow_engine.next_action(item)
        return item if getattr(action, "reason", "") == "awaiting_approval" else None

    def approve_work_plan(self, session: CodingSession, *, by: str) -> WorkItem:
        """Record a person's design approval and launch implement."""

        def _launch(item: WorkItem, action: Launch) -> None:
            self.launch_work_stage(
                item, action.stage, requester=session.requester, backend=session.backend
            )

        item = approve_plan(
            session.work_id or "",
            by=by,
            work_store=self.work_store,
            engine=self.workflow_engine,
            launch_stage=_launch,
            plan_session=session.id,
        )
        self.temporal.record_stage(
            item.id, stage="approval", status="approved", detail=f"by={by}"
        )
        return item

    def launch_work_stage(
        self,
        item: WorkItem,
        stage: Stage,
        *,
        requester: str,
        backend: str | None = None,
        addendum: str = "",
        rerun_asked: bool = False,
    ) -> CodingSession:
        chosen_backend = backend or next(iter(self._adapters), "claude_code")
        orig_task = ""
        prior_priority = 50
        no_push, pin = False, None
        source = "api"
        prior = self._first_run(item)
        if prior is not None:
            prior_priority = prior.priority
            source = prior.source or source
            if prior.no_push and stage != "plan" and execution_mode() == "remote":
                raise BadRequestError("a no-push run keeps no branch for a later stage")
            no_push = prior.no_push
            # Local runs reuse the branch; only a remote worker pins it again.
            pin = prior.start_commit if execution_mode() == "remote" else None
            orig_task = _asked(prior.task or "")
        task = build_stage_task(
            stage, item.slug, original_task=orig_task, addendum=addendum
        )
        self.temporal.record_stage(
            item.id, stage=stage, status="started", detail=f"repo={item.repo}"
        )
        return self.start_session(
            backend=chosen_backend,
            task=task,
            requester=requester,
            repo=item.repo,
            phase=stage,
            priority=prior_priority,
            autonomy="autonomous" if item.autopilot else None,
            slug=item.slug,
            work_id=item.id,
            branch=item.branch,
            no_push=no_push,
            base_commit=pin,
            source=source,
            follow_up=True,
            rerun_asked=rerun_asked,
        )

    def _on_cli_ask(self, session_id: str, ask: dict[str, Any]) -> None:
        self.submit_ask(
            session_id,
            question=str(ask.get("question") or ""),
            options=list(ask.get("options") or []),
            recommended=ask.get("recommended"),
            phase=ask.get("phase"),
            skill=ask.get("skill"),
            reason=str(ask.get("reason") or ""),
        )

    @property
    def store(self) -> SessionStorePort:
        return self._store

    def list_backends(self) -> list[dict[str, Any]]:
        policy = catalog_policy()
        rows = []
        for a in self._adapters.values():
            info = a.probe()
            enabled = backend_enabled(a.backend_id)
            if not enabled:
                info = {**info, "available": False, "disabledReason": "not in DEV_AGENT_ENABLED_BACKENDS"}
            rows.append({**info, "enabled": enabled, "policy": policy})
        return rows

    def start_session(
        self,
        *,
        backend: str,
        task: str,
        requester: str,
        repo: str | None = None,
        host_launchers: bool = False,
        autonomy: str | None = None,
        phase: str | None = None,
        wait_timeout_sec: int | None = None,
        gates: dict[str, str] | None = None,
        skills: dict[str, list[str]] | None = None,
        priority: int = 0,
        slug: str | None = None,
        work_id: str | None = None,
        branch: str | None = None,
        base_commit: str | None = None,
        no_push: bool = False,
        source: str = "api",
        follow_up: bool = False,
        rerun_asked: bool = False,
        approver: bool = False,  # the caller could approve a design themselves
    ) -> CodingSession:
        if host_launchers:
            raise BadRequestError(
                "host_launchers forbidden — in-dev agents use MCP Hub only "
                f"({hub_sse_url() or 'Hub disabled in this env'})"
            )
        adapter = self._adapters.get(backend)
        if adapter is None:
            raise NotFoundError(f"unknown backend: {backend}")
        if not backend_enabled(backend):
            allowed = ", ".join(sorted(enabled_backends() or ()))
            log.warning(
                "start_session rejected backend=%s not enabled (enabled: %s)",
                backend,
                allowed,
            )
            raise BadRequestError(
                f"backend {backend} is not enabled in this deployment "
                f"(DEV_AGENT_ENABLED_BACKENDS={allowed})"
            )
        task_clean = (task or "").strip()
        if not task_clean:
            raise BadRequestError("task required")

        catalog = list_available_skills()
        available = catalog if catalog else None
        profiles = load_profiles()
        suggestion = suggest_skills(
            task_clean,
            phase=phase,  # None → infer from query keywords
            available=available,
            extra_phase_skills=skills,
            profiles=profiles,
        )
        requested_phase = (phase or suggestion.phase or "implement").strip().lower()
        # Only a phase the caller named can skip the design check: task keywords are not a promise,
        # and an unknown phase name would otherwise turn into implement.
        explicit = (phase or "").strip().lower()
        item = self._existing_work(
            task=task_clean, repo=(repo or "").strip(), slug=slug, work_id=work_id
        )
        # An approval is for one task: the engine's stages, a retry of it, or an approver.
        may_write = follow_up or approver or self._retries_approved_task(item, task_clean)
        design_needed = (
            explicit not in _NO_DESIGN_PHASES
            and bool((repo or "").strip())
            and self._needs_design(item, may_write=may_write)
        )
        interaction = default_session_policy(
            autonomy=autonomy or default_autonomy(),
            phase="plan" if design_needed else requested_phase,
            wait_timeout_sec=wait_timeout_sec
            if wait_timeout_sec is not None
            else ask_wait_timeout_sec(),
            gates=gates,
            skills=skills,
        )
        # Re-resolve against final phase packs (caller overrides included)
        suggestion = suggest_skills(
            task_clean,
            phase=interaction.phase,
            available=available,
            extra_phase_skills=interaction.skills,
            profiles=profiles,
        )
        interaction.suggested_skills = list(suggestion.suggested_skills)
        interaction.unavailable_skills = list(suggestion.unavailable)
        interaction.skill_instruction = suggestion.instruction

        session_id = self._store.new_id()
        repo_name = (repo or "").strip() or None
        priority = max(0, int(priority or 0))
        log.info(
            "start_session begin session_id=%s backend=%s repo=%s phase=%s autonomy=%s dry_run=%s",
            session_id,
            backend,
            repo_name or "-",
            interaction.phase,
            interaction.autonomy,
            coding_dry_run(),
        )

        if repo_name:
            self._reject_if_same_work_live(
                repo=repo_name, task=task_clean, slug=slug, branch=branch
            )

        # Normalized here: the instructions, the worktree and the evidence readers must agree.
        effective_slug = derive_slug(task_clean, slug, kind=kind_for(task_clean)) if (slug or repo_name) else None
        feature_key = resolve_feature_key(
            slug=effective_slug, work_id=work_id, session_id=session_id
        )
        active_count = sum(1 for s in self._store.list(limit=200) if s.status == "running")
        self.guardrails.check_and_record(
            feature_key,
            priority=priority,
            session_id=session_id,
            active_sessions=active_count,
        )

        # Added after the duplicate-work check, which compares the caller's own task.
        if design_needed:
            slug = effective_slug
            task_clean = (
                f"{task_clean}\n\nStage requirements (plan): "
                f"{stage_instruction('plan', effective_slug)}"
            )

        if execution_mode() == "remote":
            session = new_remote_session(
                session_id=session_id,
                backend=backend,
                task=task_clean,
                requester=requester,
                repo=repo_name,
                slug=slug,
            )
            if branch:
                session.branch = branch
            session.start_commit = base_commit
            session.no_push = no_push
            session.stage, session.source = interaction.phase, source
            session.follow_up, session.rerun_asked = follow_up, rerun_asked
            session.work_id = work_id or (
                get_or_create_work_item(
                    self.work_store,
                    self.workflow_engine,
                    repo=repo_name,
                    slug=session.slug or derive_slug(task_clean, slug, kind=kind_for(task_clean)),
                    branch=session.branch or "",
                    autopilot=interaction.autonomy == "autonomous",
                ).id
                if repo_name
                else None
            )
            if design_needed:
                session.logs.append(_DESIGN_FIRST_NOTE.format(phase=requested_phase))
            self._limit_writes(session, interaction.phase, may_write=may_write)
            return self._queue_remote(session, task_clean, interaction, priority)

        # Phase F: admit into global FIFO first (fail closed on disk/queue max).
        # Lease still acquired at start today for worktree isolation; dequeue
        # spawn respects global parallel via spawn_queue.mark_running.
        self.spawn_queue.admit(session_id, repo=repo_name, priority=priority)

        if repo_name:
            self.lease.acquire(repo_name, session_id)
            try:
                wt = self.worktrees.create(
                    repo=repo_name,
                    session_id=session_id,
                    task=task_clean,
                    slug=slug,
                    branch=branch,
                    **({"base_commit": base_commit} if base_commit else {}),
                )
            except Exception:
                log.exception(
                    "worktree create failed session_id=%s repo=%s",
                    session_id,
                    repo_name,
                )
                self.lease.release(repo_name, session_id)
                self.spawn_queue.mark_done(session_id)
                raise
        else:
            wt = None

        facts = {
            "stage": interaction.phase,
            "source": source,
            "follow_up": follow_up,
            "rerun_asked": rerun_asked,
        }
        try:
            session = adapter.start(
                task=task_clean,
                requester=requester,
                repo=repo_name,
                store=self._store,
                session_id=session_id,
                **facts,
            )
        except TypeError:
            # Older adapter signature without session_id
            session = adapter.start(
                task=task_clean,
                requester=requester,
                repo=repo_name,
                store=self._store,
                **facts,
            )
            # Re-key if adapter minted its own id
            if session.id != session_id and repo_name:
                self.lease.release(repo_name, session_id)
                self.lease.acquire(repo_name, session.id)
                session_id = session.id

        if wt is not None:
            session.worktree_path = wt.worktree_path
            session.repo_root = wt.repo_root
            session.branch = wt.branch
            session.slug = wt.slug
            session.base_sha = wt.base_sha
            session.start_commit = base_commit
            session.no_push = no_push
            session.logs.append(
                f"worktree {'reused' if wt.reused else 'isolated'}: "
                f"{wt.worktree_path} branch={wt.branch}"
            )
            log.info(
                "worktree attached session_id=%s repo_root=%s worktree_path=%s "
                "branch=%s base_sha=%s",
                session.id,
                wt.repo_root,
                wt.worktree_path,
                wt.branch,
                wt.base_sha,
            )
            # Sequential sessions on one branch (plan -> implement -> review) share a
            # worktree; two *live* sessions must never share a working directory.
            for other in self._store.list(limit=200):
                if (
                    other.id != session.id
                    and other.worktree_path
                    and other.worktree_path == session.worktree_path
                    and other.status in _LIVE_STATUSES
                ):
                    raise BadRequestError(
                        "worktree collision — sessions must not share a working directory"
                    )

        session.priority = priority
        if work_id:
            session.work_id = work_id
        elif repo_name:
            item_slug = session.slug or derive_slug(task_clean, slug, kind=kind_for(task_clean))
            item_branch = session.branch or branch_for(kind_for(task_clean), item_slug)
            session.work_id = get_or_create_work_item(
                self.work_store,
                self.workflow_engine,
                repo=repo_name,
                slug=item_slug,
                branch=item_branch,
                autopilot=interaction.autonomy == "autonomous",
            ).id
        if design_needed:
            session.logs.append(_DESIGN_FIRST_NOTE.format(phase=requested_phase))
        self._limit_writes(session, interaction.phase, may_write=may_write)
        self._seed_and_start_workflow(session, task_clean, interaction)
        if (
            not coding_dry_run()
            and session.available
            and session.status in {"queued", "running"}
            and self.runtime.can_spawn(session.backend)
        ):
            self.spawn_queue.mark_running(session.id)
            log.info(
                "start_session spawning session_id=%s backend=%s",
                session.id,
                session.backend,
            )
            self._spawn_or_release(session)
        elif not coding_dry_run() and session.available and session.status == "queued":
            session.logs.append(
                "queued — backend not spawnable locally (use Temporal worker / Phase F)"
            )
            log.info(
                "start_session queued (not spawnable) session_id=%s backend=%s",
                session.id,
                session.backend,
            )
        else:
            log.info(
                "start_session ready session_id=%s status=%s dry_run=%s",
                session.id,
                session.status,
                coding_dry_run(),
            )
        session.updated_at = time.time()
        return self._store.put(session)

    def _seed_and_start_workflow(
        self, session: CodingSession, task_clean: str, interaction: Any
    ) -> None:
        seed = self.context_seeder.seed(
            repo=session.repo,
            task=task_clean,
            skill_instruction=interaction.skill_instruction,
            suggested_skills=interaction.suggested_skills,
            unavailable_skills=interaction.unavailable_skills,
            phase=interaction.phase,
            branch=session.branch,
            slug=session.slug,
            worktree_path=session.worktree_path,
        )
        session.context_seed = seed.context_seed
        policy = interaction
        if can_autopilot(autonomy=policy.autonomy, gate=policy.gate_for(policy.phase), phase=policy.phase):
            session.context_seed += ASK_INSTRUCTION
        session.cache_hits = list(seed.cache_hits)
        session.session_policy = interaction
        for note in seed.notes:
            session.logs.append(note)
        if seed.cache_hits:
            session.logs.append(
                f"context_seed: reused {len(seed.cache_hits)} cached finding(s)"
            )
        else:
            session.logs.append("context_seed: cold start (no cache hits)")
        session.logs.append(
            f"interaction: autonomy={interaction.autonomy} "
            f"phase={interaction.phase} "
            f"suggestedSkills={interaction.suggested_skills}"
        )
        if interaction.unavailable_skills:
            session.logs.append(
                f"skills_unavailable: {interaction.unavailable_skills}"
            )
        log.info(
            "seed summary session_id=%s phase=%s suggested_skills=%s "
            "cache_hits=%s notes=%s",
            session.id,
            interaction.phase,
            interaction.suggested_skills,
            seed.cache_hits,
            seed.notes,
        )
        self.temporal.start_coding_session(
            session.id,
            {
                "repo": session.repo,
                "backend": session.backend,
                "task": task_clean,
                "worktreePath": session.worktree_path,
                "branch": session.branch,
                "cacheHits": list(session.cache_hits),
                "autonomy": interaction.autonomy,
                "phase": interaction.phase,
            },
        )

    def _require_design_to_resume(self, session: CodingSession) -> None:
        """A code session paused before the gate existed must not slip past it."""
        # docs_only is fixed when the run is created; its phase can change later.
        if session.docs_only or not session.repo or not session.work_id:
            return
        item = self.work_store.get(session.work_id)
        if item is None:
            return
        if past_design(item):
            return
        raise BadRequestError(f"cannot resume: the design for work {item.id} is not approved")

    def _limit_writes(self, session: CodingSession, phase: str, *, may_write: bool) -> None:
        item = self.work_store.get(session.work_id) if session.work_id and may_write else None
        session.docs_only = limited_to_docs(phase, session.repo, item)

    def _existing_work(
        self, *, task: str, repo: str, slug: str | None, work_id: str | None
    ) -> WorkItem | None:
        """The work item this request would join, if it is already stored."""
        if not repo:
            return None
        item = self.work_store.get(work_id) if work_id else None
        if item is None:
            key = derive_slug(task, slug, kind=kind_for(task))
            item = self.work_store.get_by_key(repo, key)
        return item

    def _first_run(self, item: WorkItem) -> CodingSession | None:
        """The run whose task the engine reuses for every later stage."""
        for st in item.stages.values():
            if st.session_ids:
                prior = self._store.get(st.session_ids[0])
                if prior is not None:
                    return prior
        return None

    def _retries_approved_task(self, item: WorkItem | None, task: str) -> bool:
        """The same words as the approved design's task, which is not implemented yet."""
        if item is None or not item.plan_approved_by:
            return False
        implement = item.stages.get("implement")
        if implement is not None and implement.status in FINISHED:
            return False
        first = self._first_run(item)
        return first is not None and _asked(first.task) == _asked(task)

    def _needs_design(self, item: WorkItem | None, *, may_write: bool) -> bool:
        """True when a code-writing request must be turned into a plan first.

        Raises while a design is waiting for approval (a second plan would be ignored),
        and for another task on work whose design is already settled.
        """
        if item is None:
            return True
        if isinstance(self.workflow_engine.next_action(item), Done):
            raise BadRequestError(
                f"work {item.id} is already finished; start new work with a new slug"
            )
        plan = item.stages.get("plan")
        status = plan.status if plan is not None else "pending"
        if past_design(item):
            if not may_write:
                raise BadRequestError(
                    f"the design for work {item.id} covers its own task only: start new work "
                    "with a new slug, or ask an approver to start this run"
                )
            return False
        if status == "passed":
            raise BadRequestError(
                f"the design for work {item.id} is waiting for approval; approve it first"
            )
        return True

    def _queue_remote(
        self,
        session: CodingSession,
        task_clean: str,
        interaction: Any,
        priority: int,
    ) -> CodingSession:
        """Remote execution: persist `queued`, then admit; a worker Job runs the CLI."""
        session.priority = priority  # every later re-admit (resume, requeue, reaper) reuses it
        self._seed_and_start_workflow(session, task_clean, interaction)
        session.logs.append("queued for a remote worker (DEV_AGENT_EXECUTION=remote)")
        session.updated_at = time.time()
        # Persist before admitting: a dispatcher in another replica must find the row.
        stored = self._store.put(session)
        try:
            self.spawn_queue.admit(session.id, repo=session.repo, priority=priority)
        except Exception as exc:
            self._store.patch(
                session.id,
                {"status": "failed", "error": "queue_admit_failed"},
                append_logs=[f"queue admit failed: {exc}"],
            )
            raise
        log.info(
            "start_session queued remote session_id=%s repo=%s branch=%s",
            session.id, session.repo or "-", session.branch,
        )
        return stored

    def _reject_if_same_work_live(
        self, *, repo: str, task: str, slug: str | None, branch: str | None = None
    ) -> None:
        """One live session per branch: point the caller at it instead of duplicating."""
        branch = branch or branch_for(kind_for(task), derive_slug(task, slug, kind=kind_for(task)))
        for other in self._store.list(limit=200):
            if (
                other.repo == repo
                and other.branch == branch
                and other.status in _LIVE_STATUSES
            ):
                log.warning(
                    "start_session same work already live repo=%s branch=%s "
                    "existing_session_id=%s status=%s",
                    repo,
                    branch,
                    other.id,
                    other.status,
                )
                raise BadRequestError(
                    f"same work already in progress: session {other.id} "
                    f"({other.status}) owns branch {branch} in {repo}; "
                    "attach to it, resume it if paused, or finish/cancel it first"
                )

    def worktree_shared_with_live(self, session: CodingSession) -> bool:
        """True when another live session uses this session's worktree."""
        return any(
            o.id != session.id
            and o.worktree_path
            and o.worktree_path == session.worktree_path
            and o.status in _LIVE_STATUSES
            for o in self._store.list(limit=200)
        )

    def session_events(
        self, session_id: str, *, after: int = 0
    ) -> list[dict[str, Any]] | None:
        if self._store.get(session_id) is None:
            return None
        return read_events(session_id, after=after)

    def record_finding(
        self,
        session_id: str,
        *,
        kind: str,
        query: str | None = None,
        body: str,
        meta: dict[str, Any] | None = None,
    ) -> CodingSession:
        session = self._store.get(session_id)
        if session is None:
            raise NotFoundError("not found")
        entry = self.research_cache.put(
            repo=session.repo,
            kind=kind,
            query=query or session.task,
            body=body,
            meta={**(meta or {}), "sessionId": session.id},
        )
        session.logs.append(f"cache_put:{kind}:{entry.key[:12]}")
        session.updated_at = time.time()
        return self._store.put(session)

    def invalidate_cache(self, *, repo: str | None = None) -> int:
        return self.research_cache.invalidate(repo=repo)

    def submit_ask(self, session_id: str, **ask: Any) -> CodingSession:
        """CLI/adapter reports a user ask. May auto-resolve or park waiting_for_user.

        Retried once on ConflictError with a fresh read: the CLI ask bridge only logs a
        failure, so a lost race would otherwise drop the ask.
        """
        try:
            return self._submit_ask_once(session_id, **ask)
        except ConflictError as exc:
            log.info("ask conflict, retrying session_id=%s: %s", session_id, exc)
            return self._submit_ask_once(session_id, **ask)

    def _submit_ask_once(
        self,
        session_id: str,
        *,
        question: str,
        options: list[str],
        recommended: str | None = None,
        phase: str | None = None,
        skill: str | None = None,
        reason: str = "",
    ) -> CodingSession:
        session = self._store.get(session_id)
        if session is None:
            raise NotFoundError("not found")
        if session.status in {"cancelled", "completed", "unavailable"}:
            raise BadRequestError(f"session not active ({session.status})")
        stored = session

        q = (question or "").strip()
        if not q:
            raise BadRequestError("question required")
        opts = [str(o).strip() for o in options if str(o).strip()]
        if not opts:
            raise BadRequestError("options required")
        rec = (recommended or opts[0]).strip()
        if rec not in opts:
            opts = [rec, *opts]
        ph = (phase or session.session_policy.phase).strip().lower()
        if session.session_policy.phase == "pr":
            ph = "pr"  # the claim in the ask cannot lift the PR stop
        if ph == "merge":
            raise BadRequestError(
                "merge asks are not supported here — use Merge Manager (human-only)"
            )

        resolution = resolve_ask(
            session.session_policy,
            phase=ph,
            options=opts,
            recommended=(recommended or "").strip(),
            question=q,
        )
        # Edit a copy; the store applies only what changed since the snapshot, atomically.
        session, snap = draft(stored)
        if resolution.wait:
            session.pending_prompt = PendingPrompt(
                question=q,
                options=opts,
                recommended=rec,
                phase=ph,
                skill=(skill or None),
                reason=reason,
                timeout_sec=session.session_policy.wait_timeout_sec,
            )
            session.status = "waiting_for_user"
            log.info(
                "ask waiting_for_user session_id=%s phase=%s option_count=%s",
                session_id,
                ph,
                len(opts),
            )
            session.logs.append(
                f"waiting_for_user phase={ph} recommended={rec!r} "
                f"options={opts} skill={skill or '-'}"
            )
        else:
            choice = resolution.choice or rec
            session.last_answer = choice
            session.pending_prompt = None
            _decide(session, stage=ph, question=q, options=opts, pick=choice, reason=reason, how="autopilot")
            if session.status == "waiting_for_user":
                session.status = "running"
            log.info(
                "ask auto_resolved session_id=%s phase=%s reason=%s",
                session_id,
                ph,
                resolution.reason,
            )
            session.logs.append(
                f"ask_auto_resolved phase={ph} choice={choice!r} "
                f"reason={resolution.reason}"
            )
        # A caller's claim cannot move a code run to a design-free phase: the phase decides
        # which stage its result is recorded against.
        if ph not in _NO_DESIGN_PHASES or session.session_policy.phase in _NO_DESIGN_PHASES:
            session.session_policy.phase = ph  # type: ignore[assignment]
        session.updated_at = time.time()
        return self._patch_delta(session_id, snap, session, frozenset({snap["status"]}))

    def answer(
        self,
        session_id: str,
        *,
        choice: str | None = None,
        use_recommended: bool = False,
    ) -> CodingSession:
        stored = self._store.get(session_id)
        if stored is None:
            raise NotFoundError("not found")
        session, snap = draft(stored)
        if session.status not in {"waiting_for_user", "paused"} or session.pending_prompt is None:
            raise BadRequestError("session is not waiting for a user answer")
        asked = session_to_dict(session)["pending_prompt"]
        ended = session.status == "paused"
        if not ended and execution_mode() == "remote":
            # The worker judges the run without reading a late answer: it would be lost.
            raise BadRequestError("the run is still finishing; answer again shortly")
        pending = session.pending_prompt
        if use_recommended or not (choice or "").strip():
            selected = pending.recommended
        else:
            selected = choice.strip()
        if selected not in pending.options:
            raise BadRequestError(
                f"choice must be one of: {pending.options}"
            )
        session.last_answer = selected
        _decide(session, stage=pending.phase, question=pending.question, options=pending.options,
                pick=selected, reason=pending.reason, how="human")
        session.pending_prompt = None
        if not ended:
            session.status = "running"
        log.info(
            "user_answered session_id=%s phase=%s",
            session_id,
            pending.phase,
        )
        session.logs.append(
            f"user_answered phase={pending.phase} choice={selected!r}"
        )
        session.updated_at = time.time()
        # Only the first answer to this question wins.
        stored = self._patch_delta(
            session_id, snap, session, frozenset({snap["status"]}), {"pending_prompt": asked}
        )
        return self.resume_session(session_id) if ended else stored

    def get_session(self, session_id: str) -> CodingSession | None:
        session = self._store.get(session_id)
        return session

    def list_sessions(self, *, limit: int = 50) -> list[CodingSession]:
        return self._store.list(limit=limit)

    def resume_session(
        self, session_id: str, *, backend: str | None = None
    ) -> CodingSession:
        """Continue a paused session in its own worktree, on the same or another backend.

        Same session id, so the event stream stays one stream. Claude resumes natively
        from the stored vendor id; every other case gets a handoff brief built from the
        checkpoint (done items, diff stat, open TODO, last output).
        """
        session = self._store.get(session_id)
        if session is None:
            raise NotFoundError("not found")
        if session.status != "paused":
            raise BadRequestError(f"only a paused session can resume (status={session.status})")
        if session.pending_prompt is not None:
            raise BadRequestError("answer the pending question first")
        self._require_design_to_resume(session)
        if op_live(session):  # the op rewrites the branch the worker would push to
            raise BadRequestError(f"cannot resume: {op_note(session)}; resume after it finishes")
        target = (backend or session.backend).strip()
        if self._adapters.get(target) is None:
            raise NotFoundError(f"unknown backend: {target}")
        if not backend_enabled(target):
            raise BadRequestError(f"backend {target} is not enabled in this deployment")
        # refuse before switching, or the paused session ends up failed for good
        if target != "claude-code" and gate_enabled() and required_for(
            session.session_policy.phase, session.task
        ) and not unproven_allowed(session.session_policy.phase):
            raise BadRequestError(f"backend {target} cannot be gated; resume on claude-code")
        if (
            execution_mode() != "remote"  # remote: a pod path; the worker re-prepares the branch
            and session.worktree_path
            and not Path(session.worktree_path).is_dir()
        ):
            raise BadRequestError("worktree is gone; start a new session on the same branch")

        feature_key = resolve_feature_key(
            slug=session.slug, work_id=session.work_id, session_id=session.id
        )
        active_count = sum(1 for s in self._store.list(limit=200) if s.status == "running")
        self.guardrails.check_and_record(
            feature_key,
            priority=session.priority,
            session_id=session.id,
            active_sessions=active_count,
            enforce_priority=False,
        )

        cp = read_checkpoint(session.id)
        prev_backend = session.backend
        same_native = (
            target == "claude-code"
            and prev_backend == "claude-code"
            and bool(session.vendor_session_id)
        )
        brief = build_handoff(session, cp)
        resume_short = load_prompt("resume_short")
        prompt = (
            resume_short + "\n\n" + brief
            if not same_native
            else resume_short
            + "".join(f"\nThe user answered \"{d['question']}\": {d['pick']}" for d in session.decisions if d.get("how") == "human")
        )
        session.backend = target
        session.status = "running"
        session.pause_reason = None
        session.error = None
        session.resume_count += 1
        session.logs.append(
            f"resumed backend={target} from={prev_backend} native={same_native} "
            f"count={session.resume_count}"
        )
        append_event(
            session.id,
            {
                "type": "resumed",
                "backend": target,
                "fromBackend": prev_backend,
                "native": same_native,
                "resumeCount": session.resume_count,
            },
        )
        if target != prev_backend:
            append_event(session.id, {"type": "handoff", "toBackend": target, "fromBackend": prev_backend})
        log.info(
            "resume_session session_id=%s from=%s to=%s native=%s open_todo=%s",
            session.id, prev_backend, target, same_native, len((cp or {}).get("todoOpen") or []),
        )
        session.updated_at = time.time()
        if execution_mode() == "remote":
            return self._requeue_remote_resume(session)
        if not coding_dry_run() and self.runtime.can_spawn(target):
            self.spawn_queue.admit(session.id, repo=session.repo, priority=session.priority)
            self.spawn_queue.mark_running(session.id)
            self._spawn_or_release(
                session,
                prompt=prompt,
                resume_id=session.vendor_session_id if same_native else None,
            )
        return self._store.put(session)

    def _spawn_or_release(self, session: CodingSession, **kw: Any) -> Any:
        """A refused start never exits, so its slot and lease are freed here."""
        handle = self.runtime.spawn(session, **kw)
        if handle is None and session.status == "failed":
            self.spawn_queue.mark_done(session.id)
            if session.repo:
                self.lease.release(session.repo, session.id)
            tracing.send(session, stage_passed=None)
        return handle

    def _requeue_remote_resume(self, session: CodingSession) -> CodingSession:
        """Remote resume: back to `queued`; the worker builds its own handoff from the checkpoint."""
        reason = session.pause_reason
        session.status = "queued"
        session.logs.append("queued for a remote worker (resume)")
        stored = self._store.put(session)
        try:
            self.spawn_queue.admit(session.id, repo=session.repo, priority=session.priority)
        except Exception as exc:
            self._store.patch(
                session.id,
                {"status": "paused", "pause_reason": reason},
                expect_status=frozenset({"queued"}),
                append_logs=[f"resume not queued: {exc}"],
            )
            raise
        return stored

    def recover_orphans(self) -> list[str]:
        """After a restart, sessions marked running with no live process become paused.

        Dry-run sessions have no process by design and are left alone. In remote
        execution the CLI runs in worker pods, never in this process, so a missing local
        process says nothing: one reaper pass decides by the repo lease instead (and the
        dispatch thread keeps running it).
        """
        if execution_mode() == "remote":
            from am_dev_agent.features.coordination import reaper

            return reaper.reap_once(
                self._store, self.lease, self, max_resumes=max_auto_resumes()
            )
        if coding_dry_run():
            return []
        paused: list[str] = []
        for s in self._store.list(limit=500):
            if s.status == "running" and not self.runtime.is_alive(s.id):
                pause_session(s, reason="worker_lost", detail="no live process after restart")
                s.cost_partial = True  # the lost run's cost was never read
                self._store.put(s)
                self.spawn_queue.mark_done(s.id)
                paused.append(s.id)
        if paused:
            log.warning("recover_orphans paused=%s", paused)
        return paused

    def cancel_session(self, session_id: str) -> CodingSession | None:
        if execution_mode() == "remote":
            return self._cancel_remote(session_id)
        session, changed = self._mark_cancelled(session_id)
        if session is None or not changed:
            return session
        notes: list[str] = []
        clear_worktree = False
        log.info("cancel_session session_id=%s repo=%s", session_id, session.repo or "-")
        self.temporal.record_stage(
            session.work_id or session.id,
            stage=session.session_policy.phase or "session",
            status="cancelled",
            detail=f"session={session_id}",
        )
        self.runtime.cancel(session.id)
        self.spawn_queue.mark_done(session.id)
        if session.repo:
            self.lease.release(session.repo, session.id)
        if session.worktree_path and self.worktree_shared_with_live(session):
            notes.append("worktree kept (in use by another live session)")
            log.info(
                "cancel keeps worktree session_id=%s path=%s",
                session.id,
                session.worktree_path,
            )
            clear_worktree = True
        elif session.worktree_path and session.repo_root:
            try:
                self.worktrees.remove(
                    repo_root=session.repo_root, worktree_path=session.worktree_path
                )
                notes.append("worktree removed")
            except Exception as exc:  # noqa: BLE001 — best-effort cleanup
                notes.append(f"worktree cleanup warning: {exc}")
            clear_worktree = True
        if not notes and not clear_worktree:
            return session
        fields: dict[str, Any] = {"worktree_path": None} if clear_worktree else {}
        return self._store.patch(
            session_id, fields, expect_status=frozenset({"cancelled"}), append_logs=notes
        )

    def _cancel_remote(self, session_id: str) -> CodingSession | None:
        """Remote: mark cancelled. Nothing local (no runtime.cancel, no worktree removal).

        With a live worker (running / waiting_for_user) only the status changes: the
        worker sees it, stops its CLI, makes its final non-forced push and then releases
        the lease and frees the queue slot itself on every exit path. Freeing them here
        would let a rebase op race that push. A dead worker's lease expires after its
        TTL; the reaper (Task 11) cleans a cancelled session without pausing it.
        Without a worker (queued / paused) the lease and slot are freed right away.
        """
        for _ in range(_CANCEL_TRIES):
            stored = self._store.get(session_id)
            if stored is None or stored.status not in _LIVE_STATUSES:
                return stored
            worker_alive = stored.status in _WORKER_ALIVE
            try:
                session = self._store.patch(
                    session_id,
                    {"status": "cancelled"},
                    # same group as read: queued -> running must not slip through as "no worker"
                    expect_status=_WORKER_ALIVE if worker_alive else _LIVE_STATUSES - _WORKER_ALIVE,
                    append_logs=["cancelled by operator"],
                )
            except ConflictError:  # moved meanwhile: look again
                continue
            log.info(
                "cancel_session remote session_id=%s repo=%s worker_alive=%s",
                session_id, session.repo or "-", worker_alive,
            )
            if not worker_alive:
                self.spawn_queue.mark_done(session.id)
                if session.repo:
                    self.lease.release(session.repo, session.id)
            return session
        raise ConflictError(f"session {session_id} kept changing while cancelling")

    def _patch_delta(
        self,
        session_id: str,
        snap: dict[str, Any],
        edited: CodingSession,
        expect_status: frozenset[str],
        expect_fields: dict[str, Any] | None = None,
    ) -> CodingSession:
        fields, lines = delta(snap, edited)
        return self._store.patch(
            session_id, fields, expect_status=expect_status, append_logs=lines,
            expect_fields=expect_fields,
        )

    def _mark_cancelled(self, session_id: str) -> tuple[CodingSession | None, bool]:
        """Set status cancelled atomically; (session, whether this call cancelled it)."""
        for _ in range(_CANCEL_TRIES):
            stored = self._store.get(session_id)
            if stored is None or stored.status in {"completed", "cancelled"}:
                return stored, False
            edit, snap = draft(stored)
            if snap["status"] in {"completed", "cancelled"}:
                return stored, False
            edit.status = "cancelled"
            edit.updated_at = time.time()
            edit.logs.append("cancelled by operator")
            try:
                return self._patch_delta(
                    session_id, snap, edit, frozenset({snap["status"]})
                ), True
            except ConflictError:
                continue  # status moved under us; look again
        raise ConflictError(f"session {session_id} kept changing while cancelling")

    def session_logs(self, session_id: str, *, limit: int = 100) -> list[str] | None:
        session = self._store.get(session_id)
        if session is None:
            return None
        return session.logs[-max(1, min(limit, 500)) :]


def default_registry() -> CodingBackendRegistry:
    return CodingBackendRegistry()
