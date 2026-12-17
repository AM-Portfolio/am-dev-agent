"""In-memory session store (local-first)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession


@dataclass
class MemorySessionStore:
    _sessions: dict[str, CodingSession] = field(default_factory=dict)

    def put(self, session: CodingSession) -> CodingSession:
        self._sessions[session.id] = session
        return session

    def get(self, session_id: str) -> CodingSession | None:
        return self._sessions.get(session_id)

    def list(self, *, limit: int = 50) -> list[CodingSession]:
        rows = sorted(
            self._sessions.values(), key=lambda s: s.created_at, reverse=True
        )
        return rows[: max(1, min(limit, 200))]

    def new_id(self) -> str:
        return f"code-{uuid.uuid4().hex[:12]}"
