"""Postgres idempotency map: dev_agent.idempotency(key, session_id, created_at)."""

from __future__ import annotations

import time
from typing import Any

_INSERT = (
    "insert into idempotency (key, session_id, created_at) values (%s, %s, %s) "
    "on conflict (key) do nothing"
)
_GET = "select session_id from idempotency where key = %s"
_REPLACE = (
    "insert into idempotency (key, session_id, created_at) values (%s, %s, %s) "
    "on conflict (key) do update set session_id = excluded.session_id, "
    "created_at = excluded.created_at where idempotency.session_id = %s"
)


class PgIdempotencyStore:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def get(self, key: str) -> str | None:
        k = (key or "").strip()
        if not k:
            return None
        with self._pool.connection() as conn:
            row = conn.execute(_GET, (k,)).fetchone()
        return str(row[0]) if row else None

    def put_if_absent(self, key: str, session_id: str) -> str:
        k = (key or "").strip()
        if not k:
            return session_id
        with self._pool.connection() as conn:
            conn.execute(_INSERT, (k, session_id, time.time()))
            row = conn.execute(_GET, (k,)).fetchone()
        return str(row[0]) if row else session_id

    def replace_if(self, key: str, old_session_id: str, new_session_id: str) -> str:
        k = (key or "").strip()
        if not k:
            return new_session_id
        with self._pool.connection() as conn:
            conn.execute(_REPLACE, (k, new_session_id, time.time(), old_session_id))
            row = conn.execute(_GET, (k,)).fetchone()
        return str(row[0]) if row else new_session_id
