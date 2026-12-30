"""In-memory session store (local-first)."""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from am_dev_agent.adapters.session_store.patching import (
    FINISHED_STATUSES,
    apply_claim,
    apply_fields,
    check_fields,
    check_status,
    finished_between,
    prepare_expect_fields,
    prepare_fields,
    stamp_finished,
)
from am_dev_agent.shared.errors import NotFoundError

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession


@dataclass
class MemorySessionStore:
    _sessions: dict[str, CodingSession] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def put(self, session: CodingSession) -> CodingSession:
        with self._lock:
            stamp_finished(session, time.time())
            session.version += 1
            self._sessions[session.id] = session
            return session

    def get(self, session_id: str) -> CodingSession | None:
        return self._sessions.get(session_id)

    def list(self, *, limit: int = 50) -> list[CodingSession]:
        with self._lock:
            rows = sorted(self._sessions.values(), key=lambda s: s.created_at, reverse=True)
        return rows[: max(1, min(limit, 200))]

    def list_between(self, start: float, end: float) -> list[CodingSession]:
        with self._lock:
            return [s for s in self._sessions.values() if finished_between(s, start, end)]

    def list_live(self) -> list[CodingSession]:
        with self._lock:
            return [s for s in self._sessions.values() if s.status not in FINISHED_STATUSES]

    def patch(
        self,
        session_id: str,
        fields: dict[str, Any],
        *,
        expect_status: frozenset[str] | None = None,
        append_logs: Sequence[str] = (),
        expect_fields: Mapping[str, Any] | None = None,
    ) -> CodingSession:
        values = prepare_fields(fields)
        guard = prepare_expect_fields(expect_fields)
        with self._lock:
            stored = self._sessions.get(session_id)
            if stored is None:
                raise NotFoundError("not found")
            check_status(stored.status, expect_status)
            check_fields(stored, guard)
            return apply_fields(stored, values, append_logs)

    def claim(self, session_id: str, *, from_status: str, to_status: str) -> bool:
        with self._lock:
            return apply_claim(self._sessions.get(session_id), from_status, to_status)

    def new_id(self) -> str:
        return f"code-{uuid.uuid4().hex[:12]}"
