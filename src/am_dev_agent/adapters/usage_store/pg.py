"""Postgres usage store: dev_agent.agent_usage (migrations/004_agent_usage.sql)."""

from __future__ import annotations

from datetime import date
from typing import Any

from am_dev_agent.adapters.usage_store.port import COUNTS

_KEY = ("owner", "machine", "agent", "model", "day")
_COLUMNS = (*_KEY, *COUNTS)
_UPSERT = (
    f"insert into agent_usage ({', '.join(_COLUMNS)}) "
    f"values ({', '.join(['%s'] * len(_COLUMNS))}) "
    f"on conflict ({', '.join(_KEY)}) do update set "
    + ", ".join(f"{c} = greatest(agent_usage.{c}, excluded.{c})" for c in COUNTS)
    + ", updated_at = now()"
)


class PgUsageStore:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def upsert(self, owner: str, machine: str, rows: list[dict[str, Any]]) -> None:
        values = [
            (owner, machine, r["agent"], r["model"], r["day"], *(r[c] for c in COUNTS))
            for r in rows
        ]
        with self._pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.executemany(_UPSERT, values)

    def list(self, start: date, end: date, *, owner: str | None = None) -> list[dict[str, Any]]:
        columns = (*_COLUMNS, "updated_at")
        sql = f"select {', '.join(columns)} from agent_usage where day between %s and %s"
        params: tuple = (start, end)
        if owner is not None:
            sql, params = sql + " and owner = %s", (*params, owner)
        with self._pool.connection() as conn:
            return [dict(zip(columns, row)) for row in conn.execute(sql, params).fetchall()]
