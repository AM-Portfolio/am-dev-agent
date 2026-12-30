"""Postgres work item store: dev_agent.work_items (migrations/002_work_items.sql).

`data` holds work_item_to_dict without `version`; the `version` column is the truth.
repo / slug / branch / created_at / updated_at are denormalised copies for queries
and for the unique (repo, slug) constraint.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from am_dev_agent.adapters.work_store.codec import (
    work_item_from_dict,
    work_item_to_dict,
)
from am_dev_agent.adapters.workflow.model import WorkItem
from am_dev_agent.shared.errors import ConflictError

_INSERT = (
    "insert into work_items (id, repo, slug, branch, version, data, created_at, updated_at) "
    "values (%s, %s, %s, %s, 1, %s, %s, %s) returning version"
)
_CAS = (
    "update work_items set repo = %s, slug = %s, branch = %s, data = %s, created_at = %s, "
    "updated_at = %s, version = version + 1 where id = %s and version = %s returning version"
)
_COLS = "data, version"
_GET = f"select {_COLS} from work_items where id = %s"
_GET_BY_KEY = f"select {_COLS} from work_items where repo = %s and slug = %s"
_LIST = f"select {_COLS} from work_items order by created_at desc limit %s"
_GET_MANY = f"select {_COLS} from work_items where id = any(%s)"
_OPEN = f"select {_COLS} from work_items where data ->> 'finished_at' is null"
_SINCE = f"select {_COLS} from work_items where updated_at >= %s"


def _load(data: dict[str, Any], version: int) -> WorkItem:
    return work_item_from_dict({**data, "version": int(version)})


class PgWorkItemStore:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def put(self, item: WorkItem) -> WorkItem:
        from psycopg.errors import UniqueViolation
        from psycopg.types.json import Jsonb

        doc = work_item_to_dict(item)
        doc.pop("version", None)
        key = (item.repo, item.slug, item.branch)
        times = (item.created_at, item.updated_at)
        try:
            with self._pool.connection() as conn:
                if item.version == 0:
                    row = conn.execute(_INSERT, (item.id, *key, Jsonb(doc), *times)).fetchone()
                else:
                    row = conn.execute(
                        _CAS, (*key, Jsonb(doc), *times, item.id, item.version)
                    ).fetchone()
        except UniqueViolation as exc:  # id or (repo, slug) already used
            raise ConflictError(
                f"work item id={item.id} or {item.repo}/{item.slug} already exists"
            ) from exc
        if row is None:
            raise ConflictError(f"stale work item write id={item.id} version={item.version}")
        return replace(work_item_from_dict(work_item_to_dict(item)), version=int(row[0]))

    def _one(self, sql: str, params: tuple) -> WorkItem | None:
        with self._pool.connection() as conn:
            row = conn.execute(sql, params).fetchone()
        return _load(*row) if row else None

    def get(self, work_id: str) -> WorkItem | None:
        return self._one(_GET, (work_id,))

    def get_by_key(self, repo: str, slug: str) -> WorkItem | None:
        return self._one(_GET_BY_KEY, (repo, slug))

    def list(self, *, limit: int = 50) -> list[WorkItem]:
        with self._pool.connection() as conn:
            rows = conn.execute(_LIST, (max(1, min(limit, 200)),)).fetchall()
        return [_load(data, version) for data, version in rows]

    def _many(self, sql: str, params: tuple) -> list[WorkItem]:
        with self._pool.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_load(data, version) for data, version in rows]

    def get_many(self, ids: list[str]) -> list[WorkItem]:
        return self._many(_GET_MANY, (list(ids),)) if ids else []

    def list_open(self) -> list[WorkItem]:
        return self._many(_OPEN, ())

    def list_updated_since(self, ts: float) -> list[WorkItem]:
        return self._many(_SINCE, (ts,))
