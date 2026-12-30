"""Reaper: lease-driven recovery of lost remote workers (DEV_AGENT_EXECUTION=remote).

One pass (reap_once) runs on the dispatch thread every DEV_AGENT_REAP_INTERVAL_SEC:

- A `running` / `waiting_for_user` session whose worker is gone (repo lease absent or
  expired; for a session without a repo, no live queue slot) and whose last write is
  older than DEV_AGENT_REAP_GRACE_SEC (a worker that is just starting is left alone) is
  paused `worker_lost`. Then, below DEV_AGENT_MAX_AUTO_RESUMES, registry.resume_session
  re-queues it (resume_count + 1); at the cap it stays paused with a `resume_exhausted`
  event. resume_count counts every resume, manual ones (operator / API) included, so a
  session resumed by hand twice gets no automatic resume with the default cap of 2.
- A `queued` session older than DEV_AGENT_REAP_QUEUED_AGE_SEC that is in neither the
  waiting nor the running set of the queue (API crash between dequeue and launch, a Job
  that never started, a worker that handed it back but could not re-admit it) is
  re-admitted with its own priority. A live op marker does not matter: the dispatch
  loop defers such a session.

Nothing else is touched: terminal sessions (cancelled, completed, failed, ...) and
paused ones are never paused or resumed; a dead worker's lease and queue slot expire
by their TTLs.

Safe in several API replicas: the pause is a patch guarded by status and resume_count,
so exactly one replica wins it (a replica with a stale list cannot pause the next run),
and only the winner resumes. Any doubt (store, lease or queue error) means "leave it".
"""

from __future__ import annotations

import time
from typing import Any

from am_dev_agent.adapters.coding.checkpoint import restamp_checkpoint
from am_dev_agent.adapters.coding.runtime import append_event
from am_dev_agent.shared.config import reap_grace_sec, reap_queued_age_sec
from am_dev_agent.shared.errors import ConflictError, NotFoundError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("dispatch.reaper")

REASON = "worker_lost"
_WORKER_ALIVE = frozenset({"running", "waiting_for_user"})
_QUEUED = frozenset({"queued"})
_LIST_LIMIT = 500


def reap_once(
    store: Any,
    leases: Any,
    registry: Any,
    *,
    max_resumes: int,
    queue: Any = None,
    now: float | None = None,
) -> list[str]:
    """One pass; returns the ids it acted on (reaped or re-admitted)."""
    queue = queue if queue is not None else registry.spawn_queue
    now = time.time() if now is None else now
    grace, queued_age = reap_grace_sec(), reap_queued_age_sec()
    holders: dict[str, set[str] | None] = {}  # repo -> live lease holders (None: unknown)
    acted: list[str] = []
    for s in store.list(limit=_LIST_LIMIT):
        try:
            if s.status in _WORKER_ALIVE and now - s.updated_at >= grace:
                if _worker_gone(s, leases, queue, holders) and _reap(s, store, queue, registry, max_resumes):
                    acted.append(s.id)
            elif s.status == "queued" and now - s.updated_at >= queued_age:
                if _readmit(s, store, queue):
                    acted.append(s.id)
        except Exception:  # noqa: BLE001 - one bad session must not stop the pass
            log.exception("reaper failed on session_id=%s; next pass retries", s.id)
    if acted:
        log.warning("reaper acted on %s", acted)
    return acted


def _worker_gone(s: Any, leases: Any, queue: Any, holders: dict[str, set[str] | None]) -> bool:
    """True only when it is certain no worker holds the session."""
    if not s.repo:  # no lease without a repo: the worker's renewed queue slot is its pulse
        try:
            return not queue.contains(s.id)
        except Exception:  # noqa: BLE001
            log.warning("queue check failed session_id=%s; not reaping", s.id, exc_info=True)
            return False
    if s.repo not in holders:
        try:
            holders[s.repo] = {r.session_id for r in leases.occupants(s.repo)}
        except Exception:  # noqa: BLE001
            log.warning("lease check failed repo=%s; not reaping", s.repo, exc_info=True)
            holders[s.repo] = None
    held = holders[s.repo]
    return held is not None and s.id not in held


def _reap(s: Any, store: Any, queue: Any, registry: Any, max_resumes: int) -> bool:
    detail = f"no repo lease for {s.repo}" if s.repo else "no live queue slot"
    try:
        paused = store.patch(
            s.id,
            {"status": "paused", "pause_reason": REASON, "error": None, "cost_partial": True},
            expect_status=_WORKER_ALIVE,
            # the run this pass saw: a resumed (newer) run is not paused on a stale read
            expect_fields={"resume_count": s.resume_count},
            append_logs=[f"paused reason={REASON} detail=reaper: {detail}"],
        )
    except (ConflictError, NotFoundError):
        return False  # another replica reaped it, or it moved on
    log.warning("reaper paused session_id=%s reason=%s (%s)", s.id, REASON, detail)
    _record_pause(paused, detail)
    try:
        queue.mark_done(s.id)  # the dead worker's running slot, if it has not expired yet
    except Exception:  # noqa: BLE001 - it expires on its own
        log.warning("queue mark_done failed session_id=%s", s.id, exc_info=True)
    if paused.resume_count >= max_resumes:
        _exhausted(paused, store, max_resumes)
        return True
    try:
        registry.resume_session(s.id)
    except Exception as exc:  # noqa: BLE001 - stays paused; an operator can resume it
        log.warning("auto-resume failed session_id=%s: %s", s.id, exc)
        _log(store, s.id, f"auto-resume failed: {exc}")
    return True


def _record_pause(session: Any, detail: str) -> None:
    """Events and the checkpoint reason; best effort, the pause itself is already stored."""
    try:
        append_event(session.id, {"type": REASON, "detail": f"reaper: {detail}"})
        append_event(session.id, {"type": "paused", "reason": REASON})
    except Exception:  # noqa: BLE001
        log.warning("reaper events not written session_id=%s", session.id, exc_info=True)
    try:
        restamp_checkpoint(session, reason=REASON, detail=f"reaper: {detail}")
    except Exception:  # noqa: BLE001 - the handoff then shows the worker's last reason
        log.warning("checkpoint reason not updated session_id=%s", session.id, exc_info=True)


def _exhausted(session: Any, store: Any, max_resumes: int) -> None:
    note = f"resume_exhausted: {session.resume_count} automatic resumes (max {max_resumes})"
    log.warning("reaper leaves session paused session_id=%s %s", session.id, note)
    try:
        append_event(
            session.id,
            {"type": "resume_exhausted", "resumeCount": session.resume_count, "max": max_resumes},
        )
    except Exception:  # noqa: BLE001
        log.warning("resume_exhausted event not written session_id=%s", session.id, exc_info=True)
    _log(store, session.id, note)


def _readmit(s: Any, store: Any, queue: Any) -> bool:
    try:
        if queue.contains(s.id):
            return False
    except Exception:  # noqa: BLE001 - unknown is not absent
        log.warning("queue check failed session_id=%s; not re-admitting", s.id, exc_info=True)
        return False
    queue.admit(s.id, repo=s.repo, priority=max(0, int(s.priority or 0)))
    log.warning("reaper re-admitted stuck queued session_id=%s priority=%s", s.id, s.priority)
    try:
        store.patch(
            s.id, {}, expect_status=_QUEUED,
            append_logs=["reaper: queued but in no queue set; re-admitted"],
        )
    except Exception:  # noqa: BLE001 - cancelled meanwhile: the dispatch loop drops it
        pass
    return True


def _log(store: Any, sid: str, line: str) -> None:
    try:
        store.patch(sid, {}, append_logs=[line])
    except Exception:  # noqa: BLE001
        log.warning("could not log on session_id=%s: %s", sid, line)
