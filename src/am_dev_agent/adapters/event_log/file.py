"""NDJSON file event log: cache_dir()/sessions/<id>/events.ndjson, one row per line."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from am_dev_agent.adapters.event_log.clip import clip_event
from am_dev_agent.shared.config import cache_dir


class FileEventLog:
    def __init__(self, root: Path | None = None) -> None:
        self._root = root
        self._lock = threading.Lock()
        # path -> (next idx, file size after our last write); re-seeded if size differs
        self._state: dict[Path, tuple[int, int]] = {}

    def _path(self, session_id: str) -> Path:
        return (self._root or cache_dir()) / "sessions" / session_id / "events.ndjson"

    def append(self, session_id: str, event: dict[str, Any]) -> int:
        path = self._path(session_id)
        row = {"ts": time.time(), **clip_event(event)}
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            size = path.stat().st_size if path.is_file() else 0
            cached = self._state.get(path)
            idx = cached[0] if cached and cached[1] == size else self._count(path)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            self._state[path] = (idx + 1, os.path.getsize(path))
        return idx

    def read(self, session_id: str, *, after: int = 0) -> list[dict[str, Any]]:
        path = self._path(session_id)
        if not path.is_file():
            return []
        out: list[dict[str, Any]] = []
        with path.open(encoding="utf-8") as fh:
            for idx, line in enumerate(fh):
                if idx < after:
                    continue
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    out.append({"type": "raw", "line": line, "index": idx})
        return out

    def count(self, session_id: str) -> int:
        return self._count(self._path(session_id))

    @staticmethod
    def _count(path: Path) -> int:
        if not path.is_file():
            return 0
        with path.open(encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())
