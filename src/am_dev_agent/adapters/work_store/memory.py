"""In-memory work item store (single process; same CAS rules as pg)."""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

from am_dev_agent.adapters.work_store.codec import (
    work_item_from_dict,
    work_item_to_dict,
)
from am_dev_agent.adapters.workflow.model import WorkItem
from am_dev_agent.shared.errors import ConflictError


class MemoryWorkItemStore:
    def __init__(self) -> None:
        self._rows: dict[str, dict[str, Any]] = {}  # stored as dicts: callers get copies
        self._lock = threading.Lock()

    def put(self, item: WorkItem) -> WorkItem:
        with self._lock:
            current = self._rows.get(item.id)
            if item.version == 0:
                if current is not None:
                    raise ConflictError(f"work item id={item.id} already exists")
            elif current is None or current["version"] != item.version:
                raise ConflictError(f"stale work item write id={item.id} version={item.version}")
            for other in self._rows.values():
                if other["id"] != item.id and (other["repo"], other["slug"]) == (item.repo, item.slug):
                    raise ConflictError(f"work item for {item.repo}/{item.slug} already exists")
            stored = replace(item, version=item.version + 1)
            self._rows[item.id] = work_item_to_dict(stored)
            return work_item_from_dict(self._rows[item.id])

    def get(self, work_id: str) -> WorkItem | None:
        with self._lock:
            row = self._rows.get(work_id)
            return work_item_from_dict(row) if row else None

    def get_by_key(self, repo: str, slug: str) -> WorkItem | None:
        with self._lock:
            for row in self._rows.values():
                if (row["repo"], row["slug"]) == (repo, slug):
                    return work_item_from_dict(row)
        return None

    def list(self, *, limit: int = 50) -> list[WorkItem]:
        with self._lock:
            rows = sorted(self._rows.values(), key=lambda r: r["created_at"], reverse=True)
            return [work_item_from_dict(r) for r in rows[: max(1, min(limit, 200))]]

    def get_many(self, ids: list[str]) -> list[WorkItem]:
        with self._lock:
            return [work_item_from_dict(self._rows[i]) for i in set(ids) if i in self._rows]

    def list_open(self) -> list[WorkItem]:
        with self._lock:
            return [work_item_from_dict(r) for r in self._rows.values() if r.get("finished_at") is None]

    def list_updated_since(self, ts: float) -> list[WorkItem]:
        with self._lock:
            return [work_item_from_dict(r) for r in self._rows.values() if r["updated_at"] >= ts]
