"""One dispatch pass: queued sessions -> lease -> dispatcher.launch (remote execution).

Safe in several API replicas: dequeue_ready hands each item to exactly one caller, and
the session is re-checked with patch(expect_status={"queued"}) before launching. The
session stays `queued` until the worker claims it (queued -> running, Task 9). Any
failure after dequeue puts the item back in the queue (or pauses the session when even
that fails), so nothing is lost and nothing is launched twice.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from am_dev_agent.adapters.queue.global_queue import QueueItem
from am_dev_agent.shared.config import repo_parallel_max
from am_dev_agent.shared.errors import ConflictError, NotFoundError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("dispatch.loop")

_QUEUED = frozenset({"queued"})


class _Outcome(Enum):
    LAUNCHED = "launched"
    DROPPED = "dropped"  # stale queue entry; removed, keep going
    RETRY = "retry"  # put back; stop this pass and try again next tick


def run_once(queue: Any, leases: Any, store: Any, dispatcher: Any, repo_source: Any) -> int:
    """Launch while the global cap and repo occupancy allow; returns how many launched."""
    cap = repo_parallel_max()
    mirrored: dict[str, bool] = {}

    def repo_occupant_ok(repo: str) -> bool:
        if repo not in mirrored:
            mirrored[repo] = _has(repo_source, repo)
        return mirrored[repo] and len(leases.occupants(repo)) < cap

    launched = 0
    while (item := queue.dequeue_ready(repo_occupant_ok=repo_occupant_ok)) is not None:
        outcome = _launch(item, queue, leases, store, dispatcher)
        if outcome is _Outcome.LAUNCHED:
            launched += 1
        elif outcome is _Outcome.RETRY:
            break
    # Side effects outside dequeue_ready (it may hold a lock while asking about repos).
    for repo in sorted(r for r, ok in mirrored.items() if not ok):
        try:
            dispatcher.launch_mirror(repo)
        except Exception:
            log.exception("mirror launch failed repo=%s; retrying next pass", repo)
    return launched


def _has(repo_source: Any, repo: str) -> bool:
    try:
        return bool(repo_source.has(repo))
    except Exception:
        log.exception("repo source check failed repo=%s; session stays queued", repo)
        return False


def _launch(item: QueueItem, queue: Any, leases: Any, store: Any, dispatcher: Any) -> _Outcome:
    sid = item.session_id
    session = store.get(sid)
    if session is None or session.status != "queued":
        log.info("dispatch drops session_id=%s status=%s", sid, session.status if session else "-")
        queue.mark_done(sid)
        return _Outcome.DROPPED
    if item.repo:
        try:
            leases.acquire(item.repo, sid)
        except Exception as exc:  # full (another replica won the slot) or Redis down
            log.info("dispatch lease denied session_id=%s repo=%s: %s", sid, item.repo, exc)
            _requeue(item, queue, store)
            return _Outcome.RETRY
    try:
        session = store.patch(
            sid, {}, expect_status=_QUEUED, append_logs=["dispatch: launching worker"]
        )
    except (ConflictError, NotFoundError) as exc:  # cancelled meanwhile
        log.info("dispatch skips session_id=%s: %s", sid, exc)
        _release(leases, item)
        queue.mark_done(sid)
        return _Outcome.DROPPED
    except Exception:
        log.exception("dispatch store patch failed session_id=%s", sid)
        _release(leases, item)
        _requeue(item, queue, store)
        return _Outcome.RETRY
    try:
        dispatcher.launch(session)
    except Exception as exc:
        log.exception("dispatch launch failed session_id=%s; requeued", sid)
        _release(leases, item)
        _requeue(item, queue, store, note=f"dispatch: launch failed, requeued: {exc}")
        return _Outcome.RETRY
    log.info("dispatch launched session_id=%s repo=%s", sid, item.repo or "-")
    return _Outcome.LAUNCHED


def _release(leases: Any, item: QueueItem) -> None:
    if not item.repo:
        return
    try:
        leases.release(item.repo, item.session_id)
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
        _pause(store, sid)
        return
    if note:
        try:
            store.patch(sid, {}, expect_status=_QUEUED, append_logs=[note])
        except Exception:
            log.warning("could not log requeue note session_id=%s", sid)


def _pause(store: Any, sid: str) -> None:
    try:
        store.patch(
            sid,
            {"status": "paused", "pause_reason": "dispatch_failed"},
            expect_status=_QUEUED,
            append_logs=["dispatch: could not requeue; paused (resume to retry)"],
        )
    except Exception:
        log.exception("could not pause session_id=%s after failed requeue", sid)
