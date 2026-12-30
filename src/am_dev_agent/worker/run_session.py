"""Detached single-session worker: `python -m am_dev_agent.worker.run_session <id>`.

Launched as a Kubernetes Job by the dispatcher (remote execution), which leaves the
session `queued`. The worker claims it, prepares its own checkout, runs the coding CLI
in this process through CodingRuntime (own process group, credentials scrubbed from
its environment), and is the only writer of the run's outcome.

Exit codes: 0 done (the session reached an end state the worker recorded), 1 worker
error, 2 bad usage (`--op`: ops run in am_dev_agent.worker.run_op), 10 lost lease, 11 store unavailable,
12 not claimable, 143/130 stopped by SIGTERM/SIGINT.

Ownership: the repo lease is the authority, held with owner = this run's id
(DEV_AGENT_WORKER_ID, set by the Job; else the session's worker_id), so a worker of an
earlier run of the same session can neither renew nor release it. Once it is lost the worker writes nothing
shared (no session write, checkpoint, event, queue or lease call): it kills the CLI,
pushes its own branch without force and exits 10; the reaper pauses the session.
Every store write is patch/claim (pg put() is compare-and-swap on version): the
runtime mutates the session object in place, so the worker diffs it against a
snapshot and patches what changed.

It never calls create_app()/check_remote_config() and never uses registry paths that
branch on DEV_AGENT_EXECUTION (the Job inherits `remote`, yet runs the CLI in-process).
"""

from __future__ import annotations

import argparse
import copy
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import replace, dataclass, field
from pathlib import Path
from typing import Any

from am_dev_agent.adapters.coding import tracing
from am_dev_agent.adapters.session_policy.required_skills import missing_after
from am_dev_agent.adapters.coding import proc_group
from am_dev_agent.adapters.coding.checkpoint import (
    build_handoff,
    configure_checkpoint_store,
    read_checkpoint,
    wip_commit,
    write_checkpoint,
)
from am_dev_agent.adapters.coding.runtime import configure_event_log, pause_session
from am_dev_agent.adapters.coding.session_fields import delta, draft
from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict
from am_dev_agent.adapters.coding.write_scope import limited_to_docs
from am_dev_agent.adapters.work_store.factory import build_work_store
from am_dev_agent.adapters.workflow.evidence import collect_evidence, read_design
from am_dev_agent.adapters.workflow.model import Launch, WorkItem
from am_dev_agent.adapters.workflow.service import (
    VALID_STAGES,
    advance_work_item,
    build_stage_task,
    format_failure_addendum,
)
from am_dev_agent.adapters.workflow.verdict import keep_verdict
from am_dev_agent.shared.errors import ConflictError
from am_dev_agent.shared.logging_setup import get_logger
from am_dev_agent.worker.cli_env import hide_process_from_cli, scrub_cli_env
from am_dev_agent.worker.event_spool import DEFAULT_MAX_PENDING, EventSpool
from am_dev_agent.worker.heartbeat import Every, Heartbeat, start_daemon, start_thread
from am_dev_agent.worker.workspace import (
    GIB,
    WorkspaceSaver,
    free_bytes,
    prepare_workspace,
)

log = get_logger("worker.run_session")

EXIT_DONE = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_LOST_LEASE = 10
EXIT_STORE_UNAVAILABLE = 11
EXIT_NOT_CLAIMABLE = 12

_LIVE = frozenset({"running", "waiting_for_user"})  # statuses the worker may overwrite
_STATUS_KEYS = frozenset({"status", "pause_reason", "error"})


class StopSignal:
    """Set from a signal handler; the main loop turns it into a graceful stop."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self.signum: int | None = None

    def request(self, signum: int) -> None:
        if not self._event.is_set():
            self.signum = signum
            self._event.set()

    @property
    def requested(self) -> bool:
        return self._event.is_set()

    def exit_code(self) -> int:
        return 130 if self.signum == signal.SIGINT else 143


@dataclass
class WorkerDeps:
    store: Any
    events: Any  # EventLogPort; wrapped in an EventSpool for the run
    lease: Any
    queue: Any
    checkpoints: Any
    runtime: Any  # CodingRuntime
    worktrees: Any  # GitWorktreeManager rooted at workspace_root
    repo_source: Any
    tracker: Any
    git: Any  # GitRunner (askpass auth) for pushes
    workspace_root: Path
    live: Any = None
    work_store: Any = None
    check_command: str | None = None
    worker_id: str | None = None  # lease owner of this run (DEV_AGENT_WORKER_ID)
    lease_ttl_sec: float = 60.0
    autosave_sec: float = 120.0
    min_free_gb: float = 2.0
    tick_sec: float = 1.0
    spool_max: int = DEFAULT_MAX_PENDING
    kill_grace_sec: float = 10.0  # terminate -> kill of the CLI process group
    pump_grace_sec: float = 5.0  # wait for CLI output after its exit
    stop_grace_sec: float = 20.0  # whole SIGTERM stop (watchdog hard-exits after it)
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    disk_free_bytes: Callable[[Path], int] = free_bytes
    wip_commit: Callable[[str | None, str], str | None] = field(default=wip_commit)
    start_heartbeat: Callable[[Heartbeat], Any] = start_thread
    terminate_tree: Callable[[Any], None] = proc_group.terminate_tree
    kill_tree: Callable[[Any], None] = proc_group.kill_tree
    stop_signal: StopSignal = field(default_factory=StopSignal)
    status_reader: Callable[[Callable[[], None]], Any] = start_daemon


class _RefusingCheckpoints:
    """Installed while ownership is unconfirmed: the dying CLI's pump cannot checkpoint."""

    def write(self, session_id: str, data: dict[str, Any]) -> None:
        log.warning("checkpoint write refused session_id=%s (lease not confirmed)", session_id)

    def read(self, session_id: str) -> dict[str, Any] | None:
        return None


def push_timeout(ttl: float) -> float:
    """Below ttl/2, with a floor that still lets a small push finish."""
    return max(1.0, min(60.0, 0.45 * ttl))


def run_session(session_id: str, *, deps: WorkerDeps) -> int:
    spool = EventSpool(deps.events, max_pending=deps.spool_max, sleep=deps.sleep)
    configure_event_log(spool, deps.live)
    configure_checkpoint_store(deps.checkpoints)
    runtime = deps.runtime
    runtime.on_exit = None  # the worker persists the outcome itself (patch, not put)
    runtime.env_filter = scrub_cli_env
    runtime.new_process_group = True
    try:
        return _SessionRun(session_id, deps, spool).run()
    finally:
        spool.flush()
        configure_event_log(None)
        configure_checkpoint_store(None)


class _SessionRun:
    def __init__(self, session_id: str, deps: WorkerDeps, spool: EventSpool) -> None:
        self.sid = session_id
        self.d = deps
        self.spool = spool
        self.work: Any = None  # the worker's copy; the runtime mutates it in place
        self.snap: dict[str, Any] = {}  # what the store holds of `work`
        self.handle: Any = None
        self.hb: Heartbeat | None = None
        self._hb_runner: Any = None
        self.exit_code = EXIT_DONE  # set when the claim fails
        self._saved_on_ask: Any = None
        self._fenced = False
        self.owner: str | None = deps.worker_id
        self._guard: dict[str, str] | None = None  # expect_fields on mid-run patches
        self._foreign = False  # the session was handed to another run
        self.saver = WorkspaceSaver(
            git=deps.git, tracker=deps.tracker, wip_commit=deps.wip_commit,
            push_timeout=push_timeout(deps.lease_ttl_sec),
        )

    # ------------------------------------------------------------ flow

    def run(self) -> int:
        if not self._claim():
            return self.exit_code
        try:
            return self._run_claimed()
        except Exception as exc:  # noqa: BLE001 - record it, free the slot, then exit
            log.exception("worker error session_id=%s", self.sid)
            return self._crash(exc)
        finally:
            self._stop_heartbeat()

    def _claim(self) -> bool:
        store = self.d.store
        try:
            stored = store.get(self.sid)
            if self._other_run(stored):
                self.exit_code = EXIT_NOT_CLAIMABLE
                return False
            claimed = stored is not None and store.claim(
                self.sid, from_status="queued", to_status="running"
            )
            if claimed:
                self.work, self.snap = draft(store.get(self.sid))
        except Exception:  # noqa: BLE001 - the slot may be someone else's: leave it
            log.exception("store unavailable at claim session_id=%s", self.sid)
            self.exit_code = EXIT_STORE_UNAVAILABLE
            return False
        if not claimed:
            self.exit_code = self._not_claimable()
            return False
        self.owner = self.d.worker_id or self.work.worker_id
        if self.owner and self.work.worker_id == self.owner:
            # every later patch checks the session still names this run
            self._guard = {"worker_id": self.owner}
        log.info(
            "worker claimed session_id=%s repo=%s owner=%s",
            self.sid, self.work.repo or "-", self.owner or "-",
        )
        return True

    def _other_run(self, stored: Any) -> bool:
        """A Job of an earlier run that started late: the session now belongs to another
        run. Leaves everything (the queue slot is the new run's) and claims nothing."""
        mine, current = self.d.worker_id, getattr(stored, "worker_id", None)
        if not (mine and current and mine != current):
            return False
        log.warning(
            "session belongs to another run session_id=%s owner=%s mine=%s; not claiming",
            self.sid, current, mine,
        )
        return True

    def _handed_over(self) -> bool:
        """After a ConflictError: True when the session now names another run. Then the
        worker takes the lost-lease path (writes nothing more)."""
        if self._guard is None:
            return False
        try:
            current = self.d.store.get(self.sid)
        except Exception:  # noqa: BLE001
            return False
        if current is None or current.worker_id == self.owner:
            return False
        log.error(
            "session handed to another run session_id=%s owner=%s mine=%s; stopping",
            self.sid, current.worker_id, self.owner,
        )
        self._foreign = True
        if self.hb is not None:
            self.hb.lost.set()  # the supervise loop and every final step act on it
        return True

    def _owner_kw(self) -> dict[str, str]:
        return {"owner": self.owner} if self.owner else {}

    def _run_claimed(self) -> int:
        work, d = self.work, self.d
        if work.repo:
            try:
                d.lease.acquire(work.repo, self.sid, **self._owner_kw())  # idempotent per owner
            except Exception as exc:  # noqa: BLE001 - full or Redis down
                return self._requeue(f"lease not available: {exc}", EXIT_LOST_LEASE)
        self._start_heartbeat()  # covers the clone, the worktree and the spawn
        free = d.disk_free_bytes(d.workspace_root)
        if free < d.min_free_gb * GIB:
            note = f"low disk: {free / GIB:.1f} GB free < {d.min_free_gb} GB"
            code = self._requeue(note, EXIT_NOT_CLAIMABLE)
            self._stop_heartbeat()
            self._release_lease()
            return code
        if work.repo:
            try:
                self._attach_workspace()
            except Exception as exc:  # noqa: BLE001 - git/remote problem: the session fails
                log.exception("workspace prepare failed session_id=%s", self.sid)
                work.status = "failed"
                work.error = f"workspace_failed: {str(exc)[:300]}"
                work.logs.append(f"worker: {work.error}")
                return self._finish()
        if self.hb.lost.is_set():
            return self._lost()
        if d.stop_signal.requested:  # nothing ran yet: hand it back to the queue
            code = self._requeue("worker stopped before the CLI started", d.stop_signal.exit_code())
            self._stop_heartbeat()
            self._release_lease()
            return code
        if not self._persist() and self._foreign:
            return self._lost()
        self.handle = d.runtime.spawn(work, prompt=self._resume_prompt())
        if self.handle is None:  # binary missing / not spawnable: runtime logged why
            if work.status == "running":
                work.status, work.error = "failed", work.error or "backend_not_spawnable"
            return self._finish()
        return self._supervise()

    def _supervise(self) -> int:
        d, work, hb = self.d, self.work, self.hb
        autosave = Every(d.autosave_sec, d.clock)
        killed = False
        while self._cli_alive():
            if hb.lost.is_set():
                return self._lost()
            if d.stop_signal.requested:
                return self._terminated()
            if self.spool.overflowed:
                return self._stop("store_unavailable", EXIT_STORE_UNAVAILABLE)
            if hb.cancelled.is_set() and not killed:
                killed = True
                work.logs.append("worker: session cancelled, stopping the CLI")
                self._kill_cli()
                continue
            if autosave.due() and not killed:
                self._autosave()
            d.sleep(d.tick_sec)
        self._drain_pump()
        if hb.lost.is_set():
            return self._lost()
        if self.spool.overflowed:
            return self._stop("store_unavailable", EXIT_STORE_UNAVAILABLE)
        return self._finish()

    # ------------------------------------------------------------ steps

    def _attach_workspace(self) -> None:
        work = self.work
        info = prepare_workspace(
            work, repo_source=self.d.repo_source, worktrees=self.d.worktrees,
            root=self.d.workspace_root,
        )
        work.worktree_path, work.repo_root = info.worktree_path, info.repo_root
        work.branch, work.base_sha = info.branch, info.base_sha
        work.slug = info.slug or work.slug
        work.logs.append(f"worker workspace: {info.worktree_path} branch={info.branch}")

    def _resume_prompt(self) -> str | None:
        """Handoff brief rebuilt here from the checkpoint store (the API has no local files).

        Always a brief, never a vendor-native resume: a fresh pod has no CLI session state.
        """
        if not self.work.resume_count:
            return None
        try:
            cp = read_checkpoint(self.sid)
        except Exception:  # noqa: BLE001 - resume with what git and the logs say
            log.warning("checkpoint read failed session_id=%s", self.sid, exc_info=True)
            cp = None
        brief = build_handoff(self.work, cp)
        return "Continue where you stopped. Do not redo finished work.\n\n" + brief

    def _autosave(self) -> None:
        work = self.work
        sha = self.saver.autosave(work)
        if self.hb.lost.is_set():
            return
        if sha:
            try:
                write_checkpoint(
                    work, reason="autosave", detail="periodic save by the worker", wip_sha=sha
                )
            except Exception:  # noqa: BLE001
                log.warning("autosave checkpoint failed session_id=%s", self.sid, exc_info=True)
            self.saver.refresh_changes(work)
        self._persist()  # failure is retried at the next save (snapshot does not advance)

    def _lost(self) -> int:
        """Lease lost: kill the CLI, push our own branch, write nothing shared, exit 10."""
        self.spool.mute()
        self._fence()
        self._stop_heartbeat()
        self._kill_cli()
        self._drain_pump()
        work = self.work
        if work.worktree_path:
            self.saver.commit(work, "wip before lost lease")
            self.saver.push(work)
        log.error(
            "lease lost session_id=%s; CLI stopped, branch pushed, session left to the reaper",
            self.sid,
        )
        tracing.send(work, stage_passed=None)
        return EXIT_LOST_LEASE

    def _stop(self, reason: str, code: int) -> int:
        """Kill the CLI, pause with a checkpoint, push, record, free the slot."""
        self._fence()  # the dying CLI's pump must not write before the lease is confirmed
        self._kill_cli()
        self._drain_pump()
        if not self._lease_ours():
            return self._lost()
        self._unfence()
        self._pause(reason, detail=f"worker exit {code}")
        persisted = self._persist()
        if self._foreign:  # handed to another run: its slot and lease, not ours
            return self._lost()
        self._free_slot()
        self._release_lease()
        log.warning("worker stopped session_id=%s reason=%s exit=%s", self.sid, reason, code)
        self._trace()
        return code if persisted else EXIT_STORE_UNAVAILABLE

    def _terminated(self) -> int:
        """SIGTERM/SIGINT: the same stop, inside stop_grace_sec (the watchdog backs it up)."""
        d = self.d
        code = d.stop_signal.exit_code()
        budget = max(1.0, d.stop_grace_sec)
        self._fence()
        self._kill_cli(grace=min(d.kill_grace_sec, budget / 3))
        self._drain_pump(timeout=min(d.pump_grace_sec, budget / 6))
        self._stop_heartbeat()
        if not self._lease_quick():
            return self._lost()
        self._unfence()
        self._pause("worker_terminated", detail=f"signal {d.stop_signal.signum}")
        persisted = self._persist()
        if self._foreign:  # handed to another run: its slot and lease, not ours
            return self._lost()
        self._free_slot()
        self._release_lease()
        log.warning("worker terminated session_id=%s exit=%s", self.sid, code)
        self.spool.flush()  # before the send: the stop watchdog may fire during it
        self._trace()
        return code if persisted else EXIT_STORE_UNAVAILABLE

    def _pause(self, reason: str, *, detail: str) -> None:
        work = self.work
        try:
            pause_session(work, reason=reason, detail=detail)
        except Exception:  # noqa: BLE001 - store down: still record what we can
            log.exception("pause checkpoint failed session_id=%s", self.sid)
            work.status, work.pause_reason, work.error = "paused", reason, None
            work.logs.append(f"paused reason={reason} (checkpoint not written)")
        self.saver.commit(work, f"paused ({reason})")
        self.saver.push(work)  # pause_session's own WIP commit is not tracked by the saver
        self.saver.refresh_changes(work)

    def _finish(self) -> int:
        work = self.work
        self._fence()
        if work.worktree_path:
            self.saver.finish(work)
            self.saver.refresh_changes(work)
        if work.worktree_path and (work.session_policy.phase or "") == "plan":
            # Kept on the session: the worktree does not outlive this Job.
            text = read_design(Path(work.worktree_path), work.slug or "")
            if text:
                res = work.result if isinstance(work.result, dict) else {"kind": "plan"}
                work.result = {**res, "design": text}
        if not self._lease_ours():
            return self._lost()
        self._unfence()
        self._hold_for_answer()
        persisted = self._persist()
        if self._foreign:  # handed to another run: its slot and lease, not ours
            return self._lost()
        if (persisted and self.d.work_store is not None and work.work_id
                and work.status not in {"cancelled", "paused"} and not self._stopped_under_us()):
            self._advance_work()
            keep_verdict(
                work, store=self.d.store, work_store=self.d.work_store, expect_fields=self._guard
            )
        # Read while the lease is ours: a retry cannot run, so the stage status is this run's.
        passed = tracing.stage_result(work, self.d.work_store)
        self._free_slot()
        self._release_lease()
        self._trace(passed)  # last: a slow Langfuse must not hold the slot
        log.info("worker done session_id=%s status=%s persisted=%s", self.sid, work.status, persisted)
        return EXIT_DONE if persisted else EXIT_STORE_UNAVAILABLE

    def _stopped_under_us(self) -> bool:
        """Cancelled or paused by someone else: the stored status was kept, so judge nothing."""
        if self.hb is not None and self.hb.cancelled.is_set():
            return True
        try:
            stored = self.d.store.get(self.sid)
        except Exception:  # noqa: BLE001 - nothing retries: a skipped stage would stay stuck
            log.warning("status not read, stage judged anyway session_id=%s", self.sid, exc_info=True)
            return False
        return stored is not None and stored.status in {"cancelled", "paused"}

    def _hold_for_answer(self) -> None:
        """A run that ended on a question is paused until a person answers: the stage is not judged."""
        if self.work.status != "coding_done":
            return
        try:
            stored = self.d.store.get(self.sid)
        except Exception:  # noqa: BLE001 - a question may be pending: do not call the run done
            log.warning("pending question not read session_id=%s", self.sid, exc_info=True)
            self.work.status, self.work.pause_reason = "paused", "awaiting_answer"
            return
        if stored is not None and stored.pending_prompt is not None:
            self.work.pending_prompt = stored.pending_prompt
            self.work.status, self.work.pause_reason = "paused", "awaiting_answer"

    def _trace(self, passed: bool | None = None) -> None:
        # Asks are written straight to the store by the registry, not to `work`.
        try:
            stored = self.d.store.get(self.sid)
            self.work.decisions = list(stored.decisions) if stored else self.work.decisions
        except Exception:  # noqa: BLE001
            log.warning("decision log not read for the trace session_id=%s", self.sid)
        tracing.send(self.work, stage_passed=passed)

    def _advance_work(self) -> None:
        work = self.work
        stage = (work.session_policy.phase or "").strip().lower()
        if stage not in VALID_STAGES or not work.worktree_path:
            return
        res = work.result if isinstance(work.result, dict) else {}
        evidence = collect_evidence(
            Path(work.worktree_path),
            base_sha=work.base_sha or "",
            slug=work.slug or "",
            check_command=self.d.check_command,
            plan_result=res if res.get("kind") == "plan" else None,
            review_result=res if res.get("kind") == "review" else None,
            pr_url=work.pr_url,
        )
        evidence = replace(evidence, missing_skills=missing_after(work))
        autonomy = (work.session_policy.autonomy or "").strip().lower()
        auto = autonomy != "manual"

        def _launch(item: WorkItem, action: Launch) -> None:
            from am_dev_agent.adapters.coding.remote_session import new_remote_session
            from am_dev_agent.adapters.session_policy.policy import default_session_policy

            nxt_id = self.d.store.new_id()
            orig_task = (work.task or "").split("\n\nStage requirements (", 1)[0]
            nxt = new_remote_session(
                session_id=nxt_id,
                backend=work.backend,
                task=build_stage_task(
                    action.stage,
                    item.slug,
                    original_task=orig_task,
                    addendum=format_failure_addendum(action.stage, action.failures),
                ),
                requester=work.requester,
                repo=item.repo,
                slug=item.slug,
            )
            nxt.work_id = item.id
            nxt.session_policy = default_session_policy(
                autonomy=work.session_policy.autonomy,
                phase=action.stage,
                wait_timeout_sec=work.session_policy.wait_timeout_sec,
                gates=dict(work.session_policy.gates),
                skills=dict(work.session_policy.skills),
            )
            nxt.priority = work.priority
            nxt.stage, nxt.source, nxt.follow_up = action.stage, work.source or "api", True
            nxt.no_push, nxt.start_commit = work.no_push, work.start_commit
            nxt.docs_only = limited_to_docs(action.stage, item.repo, item)
            self.d.store.put(nxt)
            self.d.queue.admit(nxt.id, repo=nxt.repo, priority=nxt.priority)

        try:
            before = self.d.work_store.get(work.work_id)
            prior = before.stages.get(stage) if before is not None else None
            first_finish = prior is None or self.sid not in prior.session_ids
            action = advance_work_item(
                work.work_id,
                self.sid,
                stage=stage,
                evidence=evidence,
                work_store=self.d.work_store,
                auto_launch=auto,
                launch_stage=_launch,
            )
            if first_finish and stage == "plan" and getattr(action, "reason", "") == "awaiting_approval":
                from am_dev_agent.adapters import notifications

                item = self.d.work_store.get(work.work_id)
                notifications.notify_design_waiting(
                    session_id=self.sid,
                    work_id=item.id,
                    repo=item.repo,
                    branch=item.branch,
                    slug=item.slug,
                    priority=work.priority,
                    plan_result=evidence.plan_result,
                )
        except Exception:  # noqa: BLE001 - never lose worker done exit on advance error
            log.exception("work item advance failed session_id=%s work_id=%s", self.sid, work.work_id)

    def _crash(self, exc: Exception) -> int:
        self._fence()
        self._kill_cli()
        self._drain_pump()  # the pump may still be adding the run's cost
        if not self._lease_ours():
            return self._lost()
        self._unfence()
        self.work.status = "failed"
        self.work.error = f"worker_error: {type(exc).__name__}"
        self._persist()
        if self._foreign:
            return self._lost()
        self._free_slot()
        self._release_lease()
        self._trace()
        return EXIT_ERROR

    def _requeue(self, note: str, code: int) -> int:
        """Back to `queued` with a fresh queue entry, so another worker retries it."""
        log.warning("worker requeues session_id=%s: %s", self.sid, note)
        try:
            self.d.store.patch(
                self.sid, {"status": "queued"}, expect_status=frozenset({"running"}),
                append_logs=[f"worker: {note}; requeued"],
            )
        except Exception:  # noqa: BLE001
            log.exception("requeue status write failed session_id=%s", self.sid)
            self._free_slot()
            return EXIT_STORE_UNAVAILABLE
        self._free_slot()
        try:
            self.d.queue.admit(self.sid, repo=self.work.repo, priority=self.work.priority)
        except Exception:  # noqa: BLE001 - stays queued without an entry; reaper re-admits
            log.exception("re-admit failed session_id=%s", self.sid)
        return code

    def _not_claimable(self) -> int:
        try:
            current = self.d.store.get(self.sid)
        except Exception:  # noqa: BLE001
            current = None
        status = current.status if current else None
        log.info("session not claimable session_id=%s status=%s", self.sid, status)
        if current is not None and status not in _LIVE:
            self._free_slot()  # nobody runs it: the dispatcher's slot is stale
        return EXIT_NOT_CLAIMABLE

    # ------------------------------------------------------------ lease

    def _fence(self) -> None:
        """Until the lease is confirmed: no checkpoint, no ask write, events only buffered."""
        if self._fenced:
            return
        self._fenced = True
        configure_checkpoint_store(_RefusingCheckpoints())
        self._saved_on_ask = getattr(self.d.runtime, "on_ask", None)
        self.d.runtime.on_ask = None
        self.spool.hold()

    def _unfence(self) -> None:
        if not self._fenced:
            return
        self._fenced = False
        configure_checkpoint_store(self.d.checkpoints)
        self.d.runtime.on_ask = self._saved_on_ask
        self.spool.resume()

    def _start_heartbeat(self) -> None:
        d = self.d
        self.hb = Heartbeat(
            lease=d.lease, queue=d.queue, store=d.store, repo=self.work.repo,
            session_id=self.sid, ttl=d.lease_ttl_sec, clock=d.clock, reader=d.status_reader,
            owner=self.owner,
        )
        self._hb_runner = d.start_heartbeat(self.hb)

    def _stop_heartbeat(self) -> None:
        if self._hb_runner is not None:
            self._hb_runner.stop()
            self._hb_runner = None

    def _lease_ours(self) -> bool:
        """One lease check right before a final write (retries like a beat)."""
        if self.hb is None:
            return True
        self._stop_heartbeat()
        return self.hb.confirm(self.d.sleep)

    def _lease_quick(self) -> bool:
        """Lease check without waiting (shutdown): one beat, no backoff."""
        if self.hb is None:
            return True
        if self.hb.lost.is_set():
            return False
        self.hb.step()
        return self.hb.last_beat_ok and not self.hb.lost.is_set()

    # ------------------------------------------------------------ CLI process

    def _proc(self) -> Any:
        return getattr(self.handle, "process", None)

    def _cli_alive(self) -> bool:
        """Liveness is the CLI process itself, not its output pump."""
        proc = self._proc()
        if proc is not None:
            return proc.poll() is None
        thread = getattr(self.handle, "thread", None)
        if thread is not None:
            return thread.is_alive()
        return bool(self.handle) and self.d.runtime.is_alive(self.sid)

    def _kill_cli(self, grace: float | None = None) -> None:
        """terminate the CLI's process group, wait `grace`, then kill the group."""
        proc = self._proc()
        if proc is None:
            if self.handle is not None:
                self.d.runtime.cancel(self.sid)
            return
        if proc.poll() is not None:
            return
        d = self.d
        proc_group.stop_tree(
            proc, grace=d.kill_grace_sec if grace is None else grace,
            clock=d.clock, sleep=d.sleep, terminate=d.terminate_tree, kill=d.kill_tree,
            step=min(d.tick_sec, 0.1),
        )

    def _drain_pump(self, timeout: float | None = None) -> None:
        """Let the pump finish the CLI's output; a grandchild holding the pipe is killed."""
        thread = getattr(self.handle, "thread", None)
        if thread is None:
            return
        d = self.d
        deadline = d.clock() + (d.pump_grace_sec if timeout is None else timeout)
        while thread.is_alive() and d.clock() < deadline:
            d.sleep(min(d.tick_sec, 0.1))
        proc = self._proc()
        if thread.is_alive() and proc is not None:
            log.warning("CLI output still open after exit session_id=%s; killing its group", self.sid)
            d.kill_tree(proc)
            thread.join(timeout=2)
        if thread.is_alive():
            log.warning("CLI output pump abandoned session_id=%s", self.sid)
            if getattr(self.handle, "awaiting_result", False):
                self.work.cost_partial = True
            if self.work.status == "running" and proc is not None:
                rc = proc.poll()
                self.work.status = "coding_done" if rc == 0 else "failed"
                if rc != 0:
                    self.work.error = f"exit_{rc}"
                self.work.logs.append(f"spawn exited code={rc} (output not drained)")

    # ------------------------------------------------------------ store

    def _persist(self) -> bool:
        """Patch what changed on `work` since the last write; False if not written."""
        if self.hb is not None and self.hb.lost.is_set():
            log.warning("lease lost: not writing session_id=%s", self.sid)
            return False
        frozen = session_from_dict(copy.deepcopy(session_to_dict(self.work)))
        fields, lines = delta(self.snap, frozen)
        if not fields and not lines:
            return True
        try:
            self.d.store.patch(
                self.sid, fields, expect_status=_LIVE, append_logs=lines,
                expect_fields=self._guard,
            )
        except ConflictError:
            if self._handed_over() or not self._persist_without_status(fields, lines):
                return False
        except Exception:  # noqa: BLE001
            log.exception("store write failed session_id=%s", self.sid)
            return False
        self.snap = copy.deepcopy(session_to_dict(frozen))
        return True

    def _persist_without_status(self, fields: dict[str, Any], lines: list[str]) -> bool:
        """Status moved under us (cancelled, or paused by the reaper): keep it, save the rest."""
        keep = {k: v for k, v in fields.items() if k not in _STATUS_KEYS}
        for _ in range(2):
            try:
                current = self.d.store.get(self.sid)
                if current is None:
                    return False
                self.d.store.patch(
                    self.sid, keep, expect_status=frozenset({current.status}), append_logs=lines,
                    expect_fields=self._guard,
                )
                log.info(
                    "session status is %s; worker outcome kept out session_id=%s",
                    current.status, self.sid,
                )
                return True
            except ConflictError:
                if self._handed_over():
                    return False
                continue
            except Exception:  # noqa: BLE001
                log.exception("store write failed session_id=%s", self.sid)
                return False
        log.error("gave up writing worker outcome session_id=%s (status keeps moving)", self.sid)
        return False

    def _free_slot(self) -> None:
        try:
            self.d.queue.mark_done(self.sid)
        except Exception:  # noqa: BLE001 - the running slot expires on its own
            log.warning("queue mark_done failed session_id=%s", self.sid, exc_info=True)

    def _release_lease(self) -> None:
        repo = self.work.repo if self.work is not None else None
        if not repo:
            return
        try:
            self.d.lease.release(repo, self.sid, **self._owner_kw())
        except Exception:  # noqa: BLE001 - expires after the TTL
            log.warning("lease release failed session_id=%s", self.sid, exc_info=True)


# ---------------------------------------------------------------- signals


def make_signal_handler(
    stop: StopSignal,
    *,
    grace: float,
    hard_exit: Callable[[int], Any] = os._exit,
    timer: Any = threading.Timer,
) -> Callable[[int, Any], None]:
    """Request a graceful stop; a watchdog hard-exits if it takes longer than `grace`."""

    def handler(signum: int, _frame: Any) -> None:
        first = not stop.requested
        stop.request(signum)
        if first:
            log.warning("signal %s: stopping within %.0fs", signum, grace)
            watchdog = timer(grace, hard_exit, args=(stop.exit_code(),))
            watchdog.daemon = True
            watchdog.start()

    return handler


def install_signal_handlers(
    stop: StopSignal, *, grace: float, hard_exit: Callable[[int], Any] = os._exit
) -> None:
    handler = make_signal_handler(stop, grace=grace, hard_exit=hard_exit)
    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):  # SIGBREAK: Windows console close
        sig = getattr(signal, name, None)
        if sig is not None:
            signal.signal(sig, handler)


# ---------------------------------------------------------------- wiring


def build_worker_deps() -> WorkerDeps:
    """Real adapters from DEV_AGENT_* config. No API startup checks, no execution-mode branches."""
    from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker
    from am_dev_agent.adapters.checkpoint_store.factory import build_checkpoint_store
    from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
    from am_dev_agent.adapters.coding.runtime import CodingRuntime
    from am_dev_agent.adapters.event_log.factory import build_event_log, build_live_events
    from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
    from am_dev_agent.adapters.queue.factory import build_spawn_queue
    from am_dev_agent.adapters.repo_lease.factory import build_repo_lease
    from am_dev_agent.adapters.repo_source.factory import build_repo_source
    from am_dev_agent.adapters.repo_source.gitcmd import GitRunner
    from am_dev_agent.adapters.session_store.factory import build_session_store
    from am_dev_agent.shared import config

    store = build_session_store()
    live = build_live_events()
    lease = build_repo_lease()
    queue = build_spawn_queue()
    root = config.workspace_root()
    worktrees = GitWorktreeManager(root=root)
    tracker = ChangeTracker()
    repo_source = build_repo_source()  # its GitRunner reads GIT_TOKEN once, here
    runtime = CodingRuntime(new_process_group=True, env_filter=scrub_cli_env)
    # Only for the CLI ask bridge (submit_ask: patch-based, no execution-mode branch).
    CodingBackendRegistry(
        store=store, lease=lease, worktrees=worktrees, tracker=tracker,
        runtime=runtime, spawn_queue=queue,
    )
    runtime.on_exit = None  # the registry's put()-based exit hook is not used here
    return WorkerDeps(
        store=store,
        events=build_event_log(live),
        lease=lease,
        queue=queue,
        checkpoints=build_checkpoint_store(),
        runtime=runtime,
        worktrees=worktrees,
        repo_source=repo_source,
        tracker=tracker,
        git=getattr(repo_source, "git", None) or GitRunner(),
        workspace_root=root,
        live=live,
        work_store=build_work_store(),
        check_command=config.env("DEV_AGENT_CHECK_COMMAND") or None,
        worker_id=config.env("DEV_AGENT_WORKER_ID") or None,
        lease_ttl_sec=float(config.lease_ttl_sec()),
        autosave_sec=config.autosave_sec(),
        min_free_gb=config.min_free_gb(),
        stop_grace_sec=config.worker_stop_grace_sec(),
    )


def _free_slot_best_effort(session_id: str) -> None:
    try:
        from am_dev_agent.adapters.queue.factory import build_spawn_queue

        build_spawn_queue().mark_done(session_id)
    except Exception:  # noqa: BLE001 - the running slot expires on its own
        log.warning("could not free queue slot session_id=%s", session_id, exc_info=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m am_dev_agent.worker.run_session")
    parser.add_argument("session_id")
    parser.add_argument("--op", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.op:
        print(
            f"ops do not run here; use: python -m am_dev_agent.worker.run_op "
            f"{args.op} {args.session_id} --seq <n>",
            file=sys.stderr,
        )
        return EXIT_USAGE

    from am_dev_agent.shared import dotenv_load
    from am_dev_agent.shared.logging_setup import configure_logging

    dotenv_load.load_dotenv_once()
    configure_logging("worker")
    if sys.platform.startswith("linux") and not hide_process_from_cli():
        log.warning("worker process is readable by the CLI: prctl failed")
    try:
        deps = build_worker_deps()
    except Exception:  # noqa: BLE001
        log.exception("worker cannot build its stores session_id=%s", args.session_id)
        _free_slot_best_effort(args.session_id)
        return EXIT_STORE_UNAVAILABLE
    install_signal_handlers(deps.stop_signal, grace=deps.stop_grace_sec)
    return run_session(args.session_id, deps=deps)


if __name__ == "__main__":
    sys.exit(main())
