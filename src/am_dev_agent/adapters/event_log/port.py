"""Event log port: append-only, per-session, ordered by a gapless idx."""

from __future__ import annotations

from typing import Any, Protocol


class EventLogPort(Protocol):
    def append(self, session_id: str, event: dict[str, Any]) -> int:
        """Store the event and return the idx it was assigned (zero-based)."""

    def read(self, session_id: str, *, after: int = 0) -> list[dict[str, Any]]:
        """Return events with idx >= after, in idx order, each including `ts`."""

    def count(self, session_id: str) -> int: ...
