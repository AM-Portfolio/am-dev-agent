"""Detached single-session worker: `python -m am_dev_agent.worker.run_session <id>`.

Launched as a Kubernetes Job by the dispatcher (remote execution), which leaves the
session `queued`. The worker claims it, prepares its own checkout, runs the coding CLI
in this process through CodingRuntime, and is the only writer of the run's outcome.

Exit codes: 0 done (the session reached an end state the worker recorded), 2 bad usage
(`--op` until Task 10), 10 lost lease, 11 store unavailable, 12 not claimable.

It never calls create_app()/check_remote_config() and never uses registry paths that
branch on DEV_AGENT_EXECUTION (the Job inherits `remote`, yet runs the CLI in-process).
Every store write is patch/claim (pg put() is compare-and-swap on version): the
runtime mutates the session object in place, so the worker diffs it against a snapshot
and patches what changed.
"""

from __future__ import annotations

import argparse
import copy
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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
from am_dev_agent.shared.errors import ConflictError
from am_dev_agent.shared.logging_setup import get_logger
from am_dev_agent.worker.event_spool import DEFAULT_MAX_PENDING, EventSpool
from am_dev_agent.worker.heartbeat import Beat, Every, Heartbeat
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
_KILL_WAIT_SEC = 30.0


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
    lease_ttl_sec: float = 60.0
    autosave_sec: float = 120.0
    min_free_gb: float = 2.0
    tick_sec: float = 1.0
    spool_max: int = DEFAULT_MAX_PENDING
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    disk_free_bytes: Callable[[Path], int] = free_bytes
    wip_commit: Callable[[str | None, str], str | None] = field(default=wip_commit)


def run_session(session_id: str, *, deps: WorkerDeps) -> int:
    spool = EventSpool(deps.events, max_pending=deps.spool_max, sleep=deps.sleep)
    configure_event_log(spool, deps.live)
    configure_checkpoint_store(deps.checkpoints)
    deps.runtime.on_exit = None  # the worker persists the outcome itself (patch, not put)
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
        self.exit_code = EXIT_DONE  # set when the claim fails
        push_timeout = max(5.0, deps.lease_ttl_sec / 2)  # a beat is never late past the TTL
        self.saver = WorkspaceSaver(
            git=deps.git, tracker=deps.tracker, wip_commit=deps.wip_commit,
            push_timeout=push_timeout,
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

    def _claim(self) -> bool:
        store = self.d.store
        try:
            stored = store.get(self.sid)
            claimed = stored is not None and store.claim(
                self.sid, from_status="queued", to_status="running"
            )
            if claimed:
                self.work, self.snap = draft(store.get(self.sid))
        except Exception:  # noqa: BLE001
            log.exception("store unavailable at claim session_id=%s", self.sid)
            self._free_slot()
            self.exit_code = EXIT_STORE_UNAVAILABLE
            return False
        if not claimed:
            self.exit_code = self._not_claimable()
            return False
        log.info("worker claimed session_id=%s repo=%s", self.sid, self.work.repo or "-")
        return True

    def _run_claimed(self) -> int:
        work, d = self.work, self.d
        if work.repo:
            try:
                d.lease.acquire(work.repo, self.sid)  # idempotent for this session id
            except Exception as exc:  # noqa: BLE001 - full or Redis down
                return self._requeue(f"lease not available: {exc}", EXIT_LOST_LEASE)
        free = d.disk_free_bytes(d.workspace_root)
        if free < d.min_free_gb * GIB:
            note = f"low disk: {free / GIB:.1f} GB free < {d.min_free_gb} GB"
            code = self._requeue(note, EXIT_NOT_CLAIMABLE)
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
        self._persist()
        self.handle = d.runtime.spawn(work, prompt=self._resume_prompt())
        if self.handle is None:  # binary missing / not spawnable: runtime logged why
            if work.status == "running":
                work.status, work.error = "failed", work.error or "backend_not_spawnable"
            return self._finish()
        return self._supervise()

    def _supervise(self) -> int:
        d, work = self.d, self.work
        heartbeat = Heartbeat(
            lease=d.lease, queue=d.queue, store=d.store, repo=work.repo,
            session_id=self.sid, interval=d.lease_ttl_sec / 3, clock=d.clock,
        )
        autosave = Every(d.autosave_sec, d.clock)
        cancelled = False
        while self._cli_alive():
            if self.spool.overflowed:
                return self._stop("store_unavailable", EXIT_STORE_UNAVAILABLE)
            if heartbeat.due():
                beat = heartbeat.beat()
                if beat is Beat.LOST:
                    return self._stop("worker_lost", EXIT_LOST_LEASE)
                if beat is Beat.CANCELLED and not cancelled:
                    cancelled = True
                    work.logs.append("worker: session cancelled, stopping the CLI")
                    d.runtime.cancel(self.sid)
            if autosave.due() and not cancelled:
                self._autosave()
            d.sleep(d.tick_sec)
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
        if sha:
            try:
                write_checkpoint(
                    work, reason="autosave", detail="periodic save by the worker", wip_sha=sha
                )
            except Exception:  # noqa: BLE001
                log.warning("autosave checkpoint failed session_id=%s", self.sid, exc_info=True)
            self.saver.refresh_changes(work)
        self._persist()  # failure is retried at the next save (snapshot does not advance)

    def _stop(self, reason: str, code: int) -> int:
        """Kill the CLI, pause with a checkpoint, push, record, free the slot."""
        self._kill_cli()
        work = self.work
        try:
            pause_session(work, reason=reason, detail=f"worker exit {code}")
        except Exception:  # noqa: BLE001 - store down: still record what we can
            log.exception("pause checkpoint failed session_id=%s", self.sid)
            work.status, work.pause_reason, work.error = "paused", reason, None
            work.logs.append(f"paused reason={reason} (checkpoint not written)")
        self.saver.commit(work, f"paused ({reason})")
        self.saver.push(work)  # pause_session's own WIP commit is not tracked by the saver
        self.saver.refresh_changes(work)
        persisted = self._persist()
        self._free_slot()
        if reason != "worker_lost":  # a lost lease is no longer ours to release
            self._release_lease()
        log.warning("worker stopped session_id=%s reason=%s exit=%s", self.sid, reason, code)
        return code if persisted else EXIT_STORE_UNAVAILABLE

    def _finish(self) -> int:
        work = self.work
        if work.worktree_path:
            self.saver.commit(work, "finished")
            if self.saver.unpushed:
                self.saver.push(work)
            self.saver.refresh_changes(work)
        persisted = self._persist()
        self._free_slot()
        self._release_lease()
        log.info("worker done session_id=%s status=%s persisted=%s", self.sid, work.status, persisted)
        return EXIT_DONE if persisted else EXIT_STORE_UNAVAILABLE

    def _crash(self, exc: Exception) -> int:
        self._kill_cli()
        self.work.status = "failed"
        self.work.error = f"worker_error: {type(exc).__name__}"
        self._persist()
        self._free_slot()
        self._release_lease()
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
            self.d.queue.admit(self.sid, repo=self.work.repo, priority=0)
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
        if status not in _LIVE:  # a live session's slot belongs to the worker running it
            self._free_slot()
        return EXIT_NOT_CLAIMABLE

    # ------------------------------------------------------------ plumbing

    def _cli_alive(self) -> bool:
        thread = getattr(self.handle, "thread", None)
        if thread is not None:
            return thread.is_alive()
        return bool(self.handle) and self.d.runtime.is_alive(self.sid)

    def _kill_cli(self) -> None:
        if self.handle is None or not self._cli_alive():
            return
        self.d.runtime.cancel(self.sid)
        deadline = self.d.clock() + _KILL_WAIT_SEC
        while self._cli_alive() and self.d.clock() < deadline:
            self.d.sleep(min(self.d.tick_sec, 0.5))
        proc = getattr(self.handle, "process", None)
        if self._cli_alive() and proc is not None:
            log.warning("CLI ignored terminate session_id=%s; killing", self.sid)
            proc.kill()
            thread = getattr(self.handle, "thread", None)
            if thread is not None:
                thread.join(timeout=10)

    def _persist(self) -> bool:
        """Patch what changed on `work` since the last successful write; False if the store is down."""
        frozen = session_from_dict(copy.deepcopy(session_to_dict(self.work)))
        fields, lines = delta(self.snap, frozen)
        if not fields and not lines:
            return True
        try:
            self.d.store.patch(self.sid, fields, expect_status=_LIVE, append_logs=lines)
        except ConflictError:
            if not self._persist_without_status(fields, lines):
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
                    self.sid, keep, expect_status=frozenset({current.status}), append_logs=lines
                )
                log.info(
                    "session status is %s; worker outcome kept out session_id=%s",
                    current.status, self.sid,
                )
                return True
            except ConflictError:
                continue
            except Exception:  # noqa: BLE001
                log.exception("store write failed session_id=%s", self.sid)
                return False
        log.warning("gave up writing worker outcome session_id=%s (status keeps moving)", self.sid)
        return True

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
            self.d.lease.release(repo, self.sid)
        except Exception:  # noqa: BLE001 - expires after the TTL
            log.warning("lease release failed session_id=%s", self.sid, exc_info=True)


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
    repo_source = build_repo_source()
    runtime = CodingRuntime()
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
        lease_ttl_sec=float(config.lease_ttl_sec()),
        autosave_sec=config.autosave_sec(),
        min_free_gb=config.min_free_gb(),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m am_dev_agent.worker.run_session")
    parser.add_argument("session_id")
    parser.add_argument("--op", default=None, help="one-shot operation (Task 10)")
    args = parser.parse_args(argv)
    if args.op:
        print(f"op {args.op!r} not supported yet (session {args.session_id})", file=sys.stderr)
        return EXIT_USAGE

    from am_dev_agent.shared.dotenv_load import load_dotenv_once
    from am_dev_agent.shared.logging_setup import configure_logging

    load_dotenv_once()
    configure_logging("worker")
    try:
        deps = build_worker_deps()
    except Exception:  # noqa: BLE001
        log.exception("worker cannot build its stores session_id=%s", args.session_id)
        return EXIT_STORE_UNAVAILABLE
    return run_session(args.session_id, deps=deps)


if __name__ == "__main__":
    sys.exit(main())
