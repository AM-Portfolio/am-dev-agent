"""One dispatch pass: queued sessions -> lease -> dispatcher.launch (remote execution).

Safe in several API replicas: dequeue_ready hands each item to exactly one caller, and
the session is re-checked with patch(expect_status={"queued"}) before launching. The
session stays `queued` until the worker claims it (queued -> running, Task 9). Any
failure after dequeue puts the item back in the queue (or pauses the session when even
that fails), so nothing is lost and nothing is launched twice. A session whose launch
keeps failing is paused (dispatch_failed) after DEV_AGENT_DISPATCH_MAX_ATTEMPTS tries,
counted in the caller-owned `attempts` dict (per process, reset on success).

The lease is taken with owner = the run's Job name, recorded on the session as
`worker_id` (the Job passes it to the worker as DEV_AGENT_WORKER_ID), so a worker of an
earlier run of the same session cannot renew or release this run's lease.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from am_dev_agent.adapters.coding.op_marker import op_live, op_note
from am_dev_agent.adapters.dispatch.job_manifest import session_job_name
from am_dev_agent.adapters.queue.global_queue import QueueItem
from am_dev_agent.shared.config import dispatch_max_attempts, repo_parallel_max
from am_dev_agent.shared.errors import ConflictError, NotFoundError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("dispatch.loop")

_QUEUED = frozenset({"queued"})
_op_wait_logged: set[tuple[str, int]] = set()  # log "waits for op" once per op attempt


class _Outcome(Enum):
    LAUNCHED = "launched"
    DROPPED = "dropped"  # stale queue entry; removed, keep going
    RETRY = "retry"  # put back; stop this pass and try again next tick
    DEFERRED = "deferred"  # an op runs on its branch: re-admitted after this pass


def run_once(
    queue: Any,
    leases: Any,
    store: Any,
    dispatcher: Any,
    repo_source: Any,
    *,
    attempts: dict[str, int] | None = None,
    guardrails: Any = None,
) -> int:
    """Launch while the global cap, guardrails, and repo occupancy allow; returns how many launched."""
    if guardrails is not None:
        ok, reason = guardrails.can_dispatch_now()
        if not ok:
            log.info("dispatch blocked by guardrails: %s", reason)
            return 0
    cap = repo_parallel_max()
    attempts = {} if attempts is None else attempts
    mirrored: dict[str, bool | None] = {}  # None: the check itself failed

    def repo_occupant_ok(repo: str) -> bool:
        if repo not in mirrored:
            mirrored[repo] = _has(repo_source, repo)
        return bool(mirrored[repo]) and len(leases.occupants(repo)) < cap

    launched = 0
    # Waiting on an op: out of the queue for the rest of this pass (so they cannot come
    # straight back to the head and block lower-priority sessions), re-admitted after it
    # with their priority.
    deferred: list[QueueItem] = []
    try:
        while (item := queue.dequeue_ready(repo_occupant_ok=repo_occupant_ok)) is not None:
            outcome = _launch(item, queue, leases, store, dispatcher, attempts)
            if outcome is _Outcome.LAUNCHED:
                launched += 1
            elif outcome is _Outcome.DEFERRED:
                deferred.append(item)
            elif outcome is _Outcome.RETRY:
                break
    finally:
        for item in deferred:
            _requeue(item, queue, store)
    # Side effects outside dequeue_ready (it may hold a lock while asking about repos).
    for repo in sorted(r for r, ok in mirrored.items() if ok is False):
        try:
            dispatcher.launch_mirror(repo)
        except Exception:
            log.exception("mirror launch failed repo=%s; retrying next pass", repo)
    return launched


def _has(repo_source: Any, repo: str) -> bool | None:
    """False only when the source answered "not there"; None when asking failed."""
    try:
        return bool(repo_source.has(repo))
    except Exception:
        log.exception("repo source check failed repo=%s; session stays queued", repo)
        return None


def _launch(
    item: QueueItem,
    queue: Any,
    leases: Any,
    store: Any,
    dispatcher: Any,
    attempts: dict[str, int],
) -> _Outcome:
    sid = item.session_id
    session = store.get(sid)
    if session is None or session.status != "queued":
        log.info("dispatch drops session_id=%s status=%s", sid, session.status if session else "-")
        queue.mark_done(sid)
        return _Outcome.DROPPED
    if op_live(session):  # an op rewrites its branch: no lease, no launch; stays queued
        key = (sid, session.op_seq)
        if key not in _op_wait_logged:
            if len(_op_wait_logged) > 1000:
                _op_wait_logged.clear()
            _op_wait_logged.add(key)
            log.info("dispatch waits session_id=%s: %s", sid, op_note(session))
        queue.mark_done(sid)  # frees the running slot now; run_once re-admits after the pass
        return _Outcome.DEFERRED
    owner = session_job_name(session)
    if item.repo:
        try:
            leases.acquire(item.repo, sid, owner=owner)
        except Exception as exc:  # full (another replica won the slot) or Redis down
            log.info("dispatch lease denied session_id=%s repo=%s: %s", sid, item.repo, exc)
            _requeue(item, queue, store)
            return _Outcome.RETRY
    try:
        session = store.patch(
            sid, {"worker_id": owner}, expect_status=_QUEUED,
            append_logs=[f"dispatch: launching worker {owner}"],
        )
    except (ConflictError, NotFoundError) as exc:  # cancelled meanwhile
        log.info("dispatch skips session_id=%s: %s", sid, exc)
        _release(leases, item, owner)
        queue.mark_done(sid)
        return _Outcome.DROPPED
    except Exception:
        log.exception("dispatch store patch failed session_id=%s", sid)
        _release(leases, item, owner)
        _requeue(item, queue, store)
        return _Outcome.RETRY
    try:
        dispatcher.launch(session)
    except Exception as exc:
        _release(leases, item, owner)
        if getattr(exc, "retryable", False):  # e.g. a finished Job removed: not a failure
            log.info("dispatch relaunch next pass session_id=%s: %s", sid, exc)
            _requeue(item, queue, store, note=f"dispatch: {getattr(exc, 'reason', exc)}; requeued")
            return _Outcome.RETRY
        tries = attempts.get(sid, 0) + 1
        if tries >= dispatch_max_attempts():
            log.error("dispatch launch failed session_id=%s attempt=%s; pausing: %s", sid, tries, exc)
            attempts.pop(sid, None)
            queue.mark_done(sid)
            _pause(store, sid, f"dispatch: launch failed {tries} times; paused (resume to retry)")
        else:
            log.warning("dispatch launch failed session_id=%s attempt=%s; requeued: %s", sid, tries, exc)
            attempts[sid] = tries
            _requeue(item, queue, store, note=f"dispatch: launch failed (attempt {tries}), requeued")
        return _Outcome.RETRY
    attempts.pop(sid, None)
    log.info("dispatch launched session_id=%s repo=%s", sid, item.repo or "-")
    return _Outcome.LAUNCHED


def _release(leases: Any, item: QueueItem, owner: str | None = None) -> None:
    if not item.repo:
        return
    try:
        leases.release(item.repo, item.session_id, owner=owner)
    except Exception:
        log.exception("lease release failed session_id=%s; it will expire", item.session_id)


def _requeue(item: QueueItem, queue: Any, store: Any, *, note: str | None = None) -> None:
    """Back to waiting (loses its FIFO position); pause the session if that fails."""
    sid = item.session_id
    queue.mark_done(sid)
    try:
        queue.admit(sid, repo=item.repo, priority=item.priority)
    except Exception:
        log.exception("requeue failed session_id=%s; pausing it", sid)
        _pause(store, sid, "dispatch: could not requeue; paused (resume to retry)")
        return
    if note:
        try:
            store.patch(sid, {}, expect_status=_QUEUED, append_logs=[note])
        except Exception:
            log.warning("could not log requeue note session_id=%s", sid)


def _pause(store: Any, sid: str, note: str) -> None:
    try:
        store.patch(
            sid,
            {"status": "paused", "pause_reason": "dispatch_failed"},
            expect_status=_QUEUED,
            append_logs=[note],
        )
    except Exception:
        log.exception("could not pause session_id=%s after failed requeue", sid)
