"""Filesystem session store — survives process restart."""

from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict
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
from am_dev_agent.shared.config import cache_dir
from am_dev_agent.shared.errors import NotFoundError

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession

__all__ = ["FilesystemSessionStore", "session_from_dict", "session_to_dict"]

_LOAD_ERRORS = (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError)


def _sessions_root() -> Path:
    return cache_dir() / "session-store"


def _session_path(root: Path, session_id: str) -> Path:
    safe = session_id.replace("/", "_").replace("\\", "_")
    return root / f"{safe}.json"


@dataclass
class FilesystemSessionStore:
    root: Path | None = None
    _cache: dict[str, CodingSession] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def __post_init__(self) -> None:
        self.root = Path(self.root) if self.root else _sessions_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self._load_all()

    def _load_all(self) -> None:
        assert self.root is not None
        for path in self.root.glob("*.json"):
            try:
                session = session_from_dict(json.loads(path.read_text(encoding="utf-8")))
                self._cache[session.id] = session
            except _LOAD_ERRORS:
                continue

    def _write(self, session: CodingSession) -> None:
        assert self.root is not None
        _session_path(self.root, session.id).write_text(
            json.dumps(session_to_dict(session), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _load(self, session_id: str) -> CodingSession | None:
        if session_id in self._cache:
            return self._cache[session_id]
        assert self.root is not None
        path = _session_path(self.root, session_id)
        if not path.is_file():
            return None
        try:
            session = session_from_dict(json.loads(path.read_text(encoding="utf-8")))
        except _LOAD_ERRORS:
            return None
        self._cache[session.id] = session
        return session

    def put(self, session: CodingSession) -> CodingSession:
        with self._lock:
            stamp_finished(session, time.time())
            session.version += 1
            self._cache[session.id] = session
            self._write(session)
            return session

    def get(self, session_id: str) -> CodingSession | None:
        with self._lock:
            return self._load(session_id)

    def list(self, *, limit: int = 50) -> list[CodingSession]:
        with self._lock:
            rows = sorted(self._cache.values(), key=lambda s: s.created_at, reverse=True)
        return rows[: max(1, min(limit, 200))]

    def list_between(self, start: float, end: float) -> list[CodingSession]:
        with self._lock:
            return [s for s in self._cache.values() if finished_between(s, start, end)]

    def list_live(self) -> list[CodingSession]:
        with self._lock:
            return [s for s in self._cache.values() if s.status not in FINISHED_STATUSES]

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
            stored = self._load(session_id)
            if stored is None:
                raise NotFoundError("not found")
            check_status(stored.status, expect_status)
            check_fields(stored, guard)
            apply_fields(stored, values, append_logs)
            self._write(stored)
            return stored

    def claim(self, session_id: str, *, from_status: str, to_status: str) -> bool:
        with self._lock:
            stored = self._load(session_id)
            if not apply_claim(stored, from_status, to_status):
                return False
            self._write(stored)
            return True

    def new_id(self) -> str:
        return f"code-{uuid.uuid4().hex[:12]}"
