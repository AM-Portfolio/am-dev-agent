"""Idempotency key → session id map (filesystem under cache dir)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from am_dev_agent.shared.config import cache_dir


class IdempotencyStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (cache_dir() / "intake" / "idempotency.json")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._map: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._map = {str(k): str(v) for k, v in data.items()}
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            self._map = {}

    def _save(self) -> None:
        self.path.write_text(
            json.dumps(self._map, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get(self, key: str) -> str | None:
        k = (key or "").strip()
        if not k:
            return None
        with self._lock:
            return self._map.get(k)

    def put(self, key: str, session_id: str) -> None:
        k = (key or "").strip()
        if not k:
            return
        with self._lock:
            self._store(k, session_id)

    def put_if_absent(self, key: str, session_id: str) -> str:
        """Record key -> session_id unless the key is taken; return the winning id."""
        k = (key or "").strip()
        if not k:
            return session_id
        with self._lock:
            existing = self._map.get(k)
            if existing:
                return existing
            self._store(k, session_id)
            return session_id

    def replace_if(self, key: str, old_session_id: str, new_session_id: str) -> str:
        """Point key at new_session_id only if it still maps to old_session_id (or nothing)."""
        k = (key or "").strip()
        if not k:
            return new_session_id
        with self._lock:
            current = self._map.get(k)
            if current and current != old_session_id:
                return current
            self._store(k, new_session_id)
            return new_session_id

    def _store(self, k: str, session_id: str) -> None:
        self._map[k] = session_id
        # Cap map size — drop oldest half if huge
        if len(self._map) > 5000:
            keys = list(self._map.keys())
            for old in keys[: len(keys) // 2]:
                self._map.pop(old, None)
        self._save()
