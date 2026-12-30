"""Postgres event log: dev_agent.events(session_id, idx, ts, payload)."""

from __future__ import annotations

import random
import time
from typing import Any

from am_dev_agent.adapters.event_log.clip import clip_event
from am_dev_agent.adapters.event_log.live import LiveEvents
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("event_log.pg")

_RETRIES = 5

# Serialises appenders per session so the retry below is only a safety net.
_LOCK = "select pg_advisory_xact_lock(hashtext(%s))"

_INSERT = (
    "insert into events (session_id, idx, ts, payload) "
    "select %s::text, coalesce(max(idx) + 1, 0), %s::double precision, %s::jsonb from events where session_id = %s "
    "returning idx"
)


class PgEventLog:
    def __init__(self, pool: Any, live: LiveEvents | None = None) -> None:
        self._pool = pool
        self._live = live

    def append(self, session_id: str, event: dict[str, Any]) -> int:
        from psycopg.errors import UniqueViolation
        from psycopg.types.json import Jsonb

        payload = Jsonb(clip_event(event))
        now = time.time()
        for attempt in range(_RETRIES):
            try:
                with self._pool.connection() as conn, conn.transaction():
                    conn.execute(_LOCK, (session_id,))
                    row = conn.execute(_INSERT, (session_id, now, payload, session_id)).fetchone()
                idx = int(row[0])
                self._notify(session_id, idx)
                return idx
            except UniqueViolation:
                if attempt == _RETRIES - 1:
                    raise
                time.sleep(random.uniform(0, 0.01 * (2**attempt)))
        raise RuntimeError("unreachable")

    def _notify(self, session_id: str, idx: int) -> None:
        if self._live is None:
            return
        try:
            self._live.publish(session_id, idx)
        except Exception as exc:  # the insert is committed; never fail the append
            log.warning("live publish failed session=%s: %s", session_id, exc)

    def read(self, session_id: str, *, after: int = 0) -> list[dict[str, Any]]:
        sql = "select ts, payload from events where session_id = %s and idx >= %s order by idx"
        with self._pool.connection() as conn:
            rows = conn.execute(sql, (session_id, after)).fetchall()
        return [{**payload, "ts": ts} for ts, payload in rows]

    def count(self, session_id: str) -> int:
        with self._pool.connection() as conn:
            row = conn.execute("select count(*) from events where session_id = %s", (session_id,)).fetchone()
        return int(row[0])
