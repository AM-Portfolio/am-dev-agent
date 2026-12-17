"""Worker heartbeat: keep the repo lease and the queue slot alive, notice a cancel.

Driven by the worker's supervisor loop (no thread): `due()` says when a beat is owed,
`beat()` does one. A beat renews the repo lease (the authority: False means another
party may now own the session, so the worker must stop), renews the global queue
slot (best effort) and re-reads the session status so an operator cancel stops the CLI
within one interval.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from typing import Any

from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("worker.heartbeat")


class Beat(Enum):
    OK = "ok"
    LOST = "lost"  # lease gone: stop the CLI and pause worker_lost
    CANCELLED = "cancelled"  # operator cancelled: stop the CLI


class Every:
    """Fires once per `interval` seconds of `clock`, first after one full interval."""

    def __init__(self, interval: float, clock: Callable[[], float]) -> None:
        self.interval = max(0.001, float(interval))
        self._clock = clock
        self._next = clock() + self.interval

    def due(self) -> bool:
        now = self._clock()
        if now < self._next:
            return False
        self._next = now + self.interval
        return True


class Heartbeat:
    def __init__(
        self,
        *,
        lease: Any,
        queue: Any,
        store: Any,
        repo: str | None,
        session_id: str,
        interval: float,
        clock: Callable[[], float],
    ) -> None:
        self._lease = lease
        self._queue = queue
        self._store = store
        self._repo = repo
        self._sid = session_id
        self._timer = Every(interval, clock)

    def due(self) -> bool:
        return self._timer.due()

    def beat(self) -> Beat:
        if self._repo and not self._renew_lease():
            log.error("lease lost session_id=%s repo=%s", self._sid, self._repo)
            return Beat.LOST
        try:
            if not self._queue.renew_running(self._sid):
                log.warning("queue slot not renewed session_id=%s (expired or freed)", self._sid)
        except Exception:  # noqa: BLE001 - the lease, not the slot, decides ownership
            log.warning("queue renew failed session_id=%s", self._sid, exc_info=True)
        try:
            current = self._store.get(self._sid)
        except Exception:  # noqa: BLE001 - store blip: the final write decides (exit 11)
            log.warning("status re-read failed session_id=%s", self._sid, exc_info=True)
            return Beat.OK
        if current is None or current.status == "cancelled":
            log.info("session cancelled session_id=%s; stopping the CLI", self._sid)
            return Beat.CANCELLED
        return Beat.OK

    def _renew_lease(self) -> bool:
        # One immediate re-check: renew() also answers False on a single Redis error.
        for _ in range(2):
            try:
                if self._lease.renew(self._repo, self._sid):
                    return True
            except Exception:  # noqa: BLE001
                log.warning("lease renew raised session_id=%s", self._sid, exc_info=True)
        return False
