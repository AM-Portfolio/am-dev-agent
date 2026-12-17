"""Postgres checkpoints: dev_agent.checkpoints(session_id, data)."""

from __future__ import annotations

from typing import Any

_UPSERT = (
    "insert into checkpoints (session_id, data) values (%s, %s) "
    "on conflict (session_id) do update set data = excluded.data"
)
_GET = "select data from checkpoints where session_id = %s"


class PgCheckpointStore:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def write(self, session_id: str, data: dict[str, Any]) -> None:
        from psycopg.types.json import Jsonb

        with self._pool.connection() as conn:
            conn.execute(_UPSERT, (session_id, Jsonb(data)))

    def read(self, session_id: str) -> dict[str, Any] | None:
        with self._pool.connection() as conn:
            row = conn.execute(_GET, (session_id,)).fetchone()
        return row[0] if row and isinstance(row[0], dict) else None
