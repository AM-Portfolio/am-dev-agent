"""Worker heartbeat: keep the repo lease and the queue slot alive, notice a cancel.

It runs on its own thread (start_thread), started right after the claim, so a slow
clone, autosave or push in the main loop never delays a beat. `step()` is one beat
and returns the seconds until the next one, so tests can drive it from a fake clock.

The repo lease is the authority. A failed renew (False, or an exception) is retried
with a short backoff; the lease is declared lost only when no renew has succeeded for
2/3 of the TTL, because RedisRepoLease.renew also answers False on a Redis blip. The
beat never decides anything else: it sets `lost` / `cancelled` and the main loop acts.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("worker.heartbeat")

LOSS_FRACTION = 2 / 3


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
        ttl: float,
        clock: Callable[[], float],
    ) -> None:
        self._lease = lease
        self._queue = queue
        self._store = store
        self._repo = repo
        self._sid = session_id
        self._clock = clock
        self.interval = max(0.01, ttl / 3)
        self.loss_window = ttl * LOSS_FRACTION
        self.backoff = max(0.01, min(1.0, ttl / 30))
        self.last_ok = clock()  # the lease was just acquired
        self.last_beat_ok = True
        self.lost = threading.Event()
        self.cancelled = threading.Event()

    # ------------------------------------------------------------ one beat

    def step(self) -> float:
        """One beat; seconds until the next one. Never raises."""
        if self.lost.is_set():
            return self.interval
        try:
            ok = self._renew_once()
        except Exception:  # noqa: BLE001 - counts as a failed renew
            log.warning("lease renew raised session_id=%s", self._sid, exc_info=True)
            ok = False
        self.last_beat_ok = ok
        if not ok:
            if self._clock() - self.last_ok >= self.loss_window:
                log.error("lease lost session_id=%s repo=%s", self._sid, self._repo)
                self.lost.set()
                return self.interval
            return self.backoff
        self.last_ok = self._clock()
        self._renew_slot()
        self._check_cancel()
        return self.interval

    def confirm(self, sleep: Callable[[float], None]) -> bool:
        """Lease still ours right now? Retries like a beat; used before final writes."""
        while not self.lost.is_set():
            delay = self.step()
            if self.lost.is_set():
                return False
            if self.last_beat_ok:
                return True
            sleep(delay)
        return False

    def _renew_once(self) -> bool:
        if not self._repo:
            return True
        return bool(self._lease.renew(self._repo, self._sid))

    def _renew_slot(self) -> None:
        try:
            if not self._queue.renew_running(self._sid):
                log.warning("queue slot not renewed session_id=%s (expired or freed)", self._sid)
        except Exception:  # noqa: BLE001 - the lease, not the slot, decides ownership
            log.warning("queue renew failed session_id=%s", self._sid, exc_info=True)

    def _check_cancel(self) -> None:
        try:
            current = self._store.get(self._sid)
        except Exception:  # noqa: BLE001 - store blip: the final write decides (exit 11)
            log.warning("status re-read failed session_id=%s", self._sid, exc_info=True)
            return
        if current is None or current.status == "cancelled":
            if not self.cancelled.is_set():
                log.info("session cancelled session_id=%s; stopping the CLI", self._sid)
            self.cancelled.set()

    # ------------------------------------------------------------ thread

    def run(self, stop: threading.Event) -> None:
        delay = self.interval
        while not stop.wait(delay):
            delay = self.step()  # step never raises, so the thread never dies early


class HeartbeatThread:
    def __init__(self, heartbeat: Heartbeat) -> None:
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=heartbeat.run, args=(self._stop,), name="worker-heartbeat", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def start_thread(heartbeat: Heartbeat) -> HeartbeatThread:
    return HeartbeatThread(heartbeat)
