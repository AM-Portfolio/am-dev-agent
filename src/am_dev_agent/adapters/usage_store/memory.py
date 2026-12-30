"""In-process usage store (tests, local runs)."""

from __future__ import annotations

import threading
from datetime import UTC, date, datetime
from typing import Any

from am_dev_agent.adapters.usage_store.port import COUNTS


class MemoryUsageStore:
    def __init__(self) -> None:
        self._rows: dict[tuple, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def upsert(self, owner: str, machine: str, rows: list[dict[str, Any]]) -> None:
        now = datetime.now(UTC)
        with self._lock:
            for row in rows:
                key = (owner, machine, row["agent"], row["model"], row["day"])
                old = self._rows.get(key, {})
                self._rows[key] = {
                    "owner": owner,
                    "machine": machine,
                    "agent": row["agent"],
                    "model": row["model"],
                    "day": row["day"],
                    **{name: max(row[name], old.get(name, 0)) for name in COUNTS},
                    "updated_at": now,
                }

    def list(self, start: date, end: date, *, owner: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(r)
                for r in self._rows.values()
                if start <= r["day"] <= end and owner in (None, r["owner"])
            ]
