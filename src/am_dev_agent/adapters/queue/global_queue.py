"""Global FIFO admit queue + parallel caps for ~1k admit/day."""

from __future__ import annotations

import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from am_dev_agent.shared.config import (
    disk_watermark_mb,
    global_parallel_max,
    queue_max,
)
from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("queue")


@dataclass
class QueueItem:
    session_id: str
    repo: str | None
    priority: int = 0  # higher first (hotfix)
    enqueued_at: float = field(default_factory=time.time)


@dataclass
class GlobalSpawnQueue:
    """Admit freely; run under global + per-repo caps. Lease acquired at dequeue time."""

    max_parallel: int | None = None
    max_depth: int | None = None
    _q: deque[QueueItem] = field(default_factory=deque)
    _running: set[str] = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _cap(self) -> int:
        return self.max_parallel if self.max_parallel is not None else global_parallel_max()

    def _depth(self) -> int:
        return self.max_depth if self.max_depth is not None else queue_max()

    def disk_ok(self, path: str | None = None) -> bool:
        target = path or "."
        try:
            usage = shutil.disk_usage(target)
        except OSError:
            return True
        free_mb = usage.free // (1024 * 1024)
        return free_mb >= disk_watermark_mb()

    def admit(
        self, session_id: str, *, repo: str | None = None, priority: int = 0
    ) -> QueueItem:
        if not self.disk_ok():
            raise BadRequestError(
                f"disk below watermark ({disk_watermark_mb()} MB) — refuse new sessions"
            )
        with self._lock:
            if len(self._q) + len(self._running) >= self._depth():
                raise BadRequestError(
                    f"queue full ({self._depth()}) — retry later"
                )
            item = QueueItem(
                session_id=session_id, repo=repo, priority=priority
            )
            if priority > 0:
                # Insert ahead of lower priority
                tmp = list(self._q)
                tmp.append(item)
                tmp.sort(key=lambda x: (-x.priority, x.enqueued_at))
                self._q = deque(tmp)
            else:
                self._q.append(item)
            log.info(
                "queue admit session_id=%s repo=%s priority=%s depth=%s",
                session_id,
                repo or "-",
                priority,
                len(self._q) + len(self._running),
            )
            return item

    def mark_running(self, session_id: str) -> None:
        with self._lock:
            self._running.add(session_id)
        log.info("queue mark_running session_id=%s", session_id)

    def mark_done(self, session_id: str) -> None:
        with self._lock:
            self._running.discard(session_id)
        log.info("queue mark_done session_id=%s", session_id)

    def dequeue_ready(self, *, repo_occupant_ok) -> QueueItem | None:
        """repo_occupant_ok(repo) -> bool — True when per-repo lease can be acquired."""
        with self._lock:
            if len(self._running) >= self._cap():
                return None
            for _ in range(len(self._q)):
                item = self._q.popleft()
                if item.repo and not repo_occupant_ok(item.repo):
                    self._q.append(item)
                    continue
                self._running.add(item.session_id)
                log.info(
                    "queue dequeue session_id=%s repo=%s",
                    item.session_id,
                    item.repo or "-",
                )
                return item
            return None

    def renew_running(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._running

    def contains(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._running or any(
                item.session_id == session_id for item in self._q
            )

    def stats(self) -> dict[str, Any]:
        with self._lock:
            depth = len(self._q)
            running = len(self._running)
            # Rough ETA: assume 15 min/task at current parallel
            eta_min = 0.0
            if running or depth:
                slots = max(1, self._cap())
                eta_min = ((depth + running) / slots) * 15.0
            return {
                "queued": depth,
                "running": running,
                "globalParallelMax": self._cap(),
                "queueMax": self._depth(),
                "etaMinutes": round(eta_min, 1),
                "diskOk": self.disk_ok(),
            }

