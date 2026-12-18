"""EventSpool: the worker's event log, which survives a short event-store outage.

It wraps the real EventLogPort and is installed as the process event log, so the CLI
pump keeps running while Postgres/Redis blip: events that cannot be written wait in a
bounded FIFO and are flushed, in order, before the next event. A first failure is
retried with a short backoff; while an outage is known (events already waiting) each
append makes a single flush attempt, so the pump is never held up for long. When more
than `max_pending` events would have to wait, the spool flags `overflowed` and drops
further events; the worker then stops the CLI and pauses the session
(store_unavailable).
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from am_dev_agent.adapters.event_log.port import EventLogPort
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("worker.spool")

DEFAULT_MAX_PENDING = 1000
_RETRIES = 3
_BACKOFF_SEC = 0.2


class EventSpool:
    def __init__(
        self,
        inner: EventLogPort,
        *,
        max_pending: int = DEFAULT_MAX_PENDING,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._inner = inner
        self._max = max(1, max_pending)
        self._sleep = sleep
        self._pending: deque[tuple[str, dict[str, Any]]] = deque()
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {}  # events written per session (for count())
        self.overflowed = False
        self.muted = False  # lease lost: this worker no longer writes the session's events
        self.held = False  # ownership being checked: buffer, write nothing yet
        self._drop_warned = False

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def append(self, session_id: str, event: dict[str, Any]) -> int:
        """idx assigned by the event log, or -1 when the event is waiting or was dropped."""
        with self._lock:
            if self.overflowed or self.muted:
                return -1
            if self.held:
                if len(self._pending) < self._max:
                    self._pending.append((session_id, dict(event)))
                elif not self._drop_warned:
                    self._drop_warned = True
                    log.warning(
                        "event spool full while held (%s waiting) session_id=%s; "
                        "further events dropped", len(self._pending), session_id,
                    )
                return -1
            if self._pending:  # outage known: one attempt to drain, no backoff
                self._flush(retries=1)
                if self._pending:
                    if len(self._pending) >= self._max:
                        self.overflowed = True
                        log.error(
                            "event spool full (%s waiting) session_id=%s; dropping events",
                            len(self._pending), session_id,
                        )
                    else:
                        self._pending.append((session_id, dict(event)))
                    return -1
            self._pending.append((session_id, dict(event)))
            last = self._flush(retries=_RETRIES)
            return last if not self._pending else -1

    def hold(self) -> None:
        with self._lock:
            self.held = True

    def resume(self) -> None:
        """End a hold: write what was buffered (once), keep going as normal."""
        with self._lock:
            self.held = False
            if not self.muted:
                self._flush(retries=1)

    def mute(self) -> None:
        """Drop everything from now on, including events still waiting."""
        with self._lock:
            self.muted = True
            self._pending.clear()

    def flush(self) -> bool:
        """Try once to write everything waiting; True when nothing is left."""
        with self._lock:
            if self.muted or self.held:
                return not self._pending
            self._flush(retries=1)
            return not self._pending

    def _flush(self, *, retries: int) -> int:
        last = -1
        while self._pending:
            sid, event = self._pending[0]
            for attempt in range(retries):
                try:
                    last = self._inner.append(sid, event)
                    break
                except Exception as exc:  # noqa: BLE001 - any store error means "retry later"
                    if attempt + 1 < retries:
                        self._sleep(_BACKOFF_SEC * (attempt + 1))
                    else:
                        log.warning(
                            "event write failed session_id=%s waiting=%s: %s",
                            sid, len(self._pending), type(exc).__name__,
                        )
                        return -1
            self._pending.popleft()
            self._counts[sid] = last + 1 if last >= 0 else self._counts.get(sid, 0) + 1
        return last

    def read(self, session_id: str, *, after: int = 0) -> list[dict[str, Any]]:
        return self._inner.read(session_id, after=after)

    def count(self, session_id: str) -> int:
        """Events of the session including those still waiting; never raises."""
        with self._lock:
            waiting = sum(1 for sid, _ in self._pending if sid == session_id)
            known = self._counts.get(session_id)
        try:
            written = self._inner.count(session_id)
        except Exception as exc:  # noqa: BLE001 - a checkpoint must still be writable
            log.warning("event count failed session_id=%s: %s", session_id, type(exc).__name__)
            written = known or 0
        return written + waiting
