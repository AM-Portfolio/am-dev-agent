"""Spawn queue port: admit, run under a global cap, hand out ready sessions."""

from __future__ import annotations

from typing import Any, Callable, Protocol

from am_dev_agent.adapters.queue.global_queue import QueueItem


class SpawnQueuePort(Protocol):
    def admit(
        self, session_id: str, *, repo: str | None = None, priority: int = 0
    ) -> QueueItem: ...

    def mark_running(self, session_id: str) -> None: ...

    def mark_done(self, session_id: str) -> None: ...

    def dequeue_ready(
        self, *, repo_occupant_ok: Callable[[str], bool]
    ) -> QueueItem | None: ...

    def renew_running(self, session_id: str) -> bool:
        """True when the session still holds a running slot and its expiry was extended."""
        ...

    def contains(self, session_id: str) -> bool:
        """True while the session waits or holds a live running slot. Read-only: never
        renews, admits or frees anything. Raises when the backend cannot answer."""
        ...

    def stats(self) -> dict[str, Any]: ...
