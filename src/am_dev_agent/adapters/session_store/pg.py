"""Postgres session store: dev_agent.sessions(id, status, repo, created_at, updated_at, version, data).

`data` holds session_to_dict without `version`; the `version` column is the truth.
status / repo / created_at / updated_at are denormalised copies for queries.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict
from am_dev_agent.adapters.session_store.patching import (
    FINISHED_STATUSES,
    changed_fields,
    codec_defaults,
    prepare_expect_fields,
    prepare_fields,
    stamp_finished,
)
from am_dev_agent.shared.errors import ConflictError, NotFoundError

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession

_INSERT = (
    "insert into sessions (id, status, repo, created_at, updated_at, version, data) "
    "values (%s, %s, %s, %s, %s, %s, %s) on conflict (id) do nothing returning version"
)
_CAS = (
    "update sessions set data = %s, status = %s, repo = %s, created_at = %s, updated_at = %s, "
    "version = version + 1 where id = %s and version = %s returning version"
)
# patching.stamp_finished in SQL, on the document {doc} with new status {status}.
_STAMP = (
    "case when {status} = any(%(fin)s::text[]) and {doc} ->> 'finished_at' is null "
    "and nullif({doc} ->> 'source', '') is not null "
    "then jsonb_build_object('finished_at', %(ts)s::double precision) else '{{}}'::jsonb end"
)
# One statement: merge only the named keys (never "logs"), append new log lines to the
# current list, and keep status / repo in step with the merged document.
_PATCH = (
    "update sessions set data = jsonb_set(data || %(f)s || "
    + _STAMP.format(doc="(data || %(f)s)", status="(data || %(f)s) ->> 'status'")
    + ", '{logs}', "
    "coalesce(data -> 'logs', '[]'::jsonb) || %(l)s), "
    "status = (data || %(f)s) ->> 'status', repo = (data || %(f)s) ->> 'repo', "
    "updated_at = %(ts)s, version = version + 1 "
    "where id = %(id)s and (%(st)s::text[] is null or status = any(%(st)s::text[]))"
    "{guard} returning data, version"
)
# expect_fields: a missing key reads as the codec's default for it (e.g. op_seq 0 on rows
# written before op_seq existed), exactly as a load would. Keys go in as parameters too.
# An explicit JSON null reads like a missing key (the codec maps both to the default).
_GUARD = (
    " and coalesce(nullif(data -> %(gk{i})s::text, 'null'::jsonb), %(gd{i})s::jsonb)"
    " = %(gv{i})s::jsonb"
)
_CLAIM = (
    "update sessions set status = %(to)s, updated_at = %(ts)s, version = version + 1, "
    "data = data || jsonb_build_object('status', %(to)s::text, 'updated_at', %(ts)s::double precision) || "
    + _STAMP.format(doc="data", status="%(to)s::text")
    + " "
    "where id = %(id)s and status = %(from)s"
)
_GET = "select data, version from sessions where id = %s"
_LIST = "select data, version from sessions order by created_at desc limit %s"
# History reads drop the large fields the metrics rollup does not read. Version -1
# never matches a row, so such a record cannot be put() back over the full one.
_SLIM = (
    "select (data #- '{session_policy,skill_instruction}') || "
    """'{"task": "", "logs": [], "result": null, "context_seed": null, "work_summary": "", """
    """"decisions": [], "changed_files": [], "touched_symbols": [], "touched_contracts": [], """
    """"cache_hits": [], "op_result": null, "last_answer": null}'::jsonb, -1 from sessions """
)
# ->> gives SQL null for a missing key and for a JSON null alike.
_BETWEEN = (
    _SLIM + "where status = any(%(fin)s::text[]) "
    "and coalesce((data ->> 'finished_at')::double precision, updated_at) >= %(start)s "
    "and coalesce((data ->> 'finished_at')::double precision, updated_at) < %(end)s"
)
_LIVE = _SLIM + "where status <> all(%(fin)s::text[])"


def _load(data: dict[str, Any], version: int) -> CodingSession:
    return session_from_dict({**data, "version": int(version)})


class PgSessionStore:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    def put(self, session: CodingSession) -> CodingSession:
        from psycopg.types.json import Jsonb

        stamp_finished(session, time.time())
        doc = session_to_dict(session)
        doc.pop("version", None)
        cols = (session.status, session.repo, session.created_at, session.updated_at)
        with self._pool.connection() as conn:
            row = conn.execute(_INSERT, (session.id, *cols, session.version + 1, Jsonb(doc))).fetchone()
            if row is None:
                row = conn.execute(_CAS, (Jsonb(doc), *cols, session.id, session.version)).fetchone()
        if row is None:
            raise ConflictError(f"stale session write id={session.id} version={session.version}")
        session.version = int(row[0])
        return session

    def get(self, session_id: str) -> CodingSession | None:
        with self._pool.connection() as conn:
            row = conn.execute(_GET, (session_id,)).fetchone()
        return _load(*row) if row else None

    def list(self, *, limit: int = 50) -> list[CodingSession]:
        with self._pool.connection() as conn:
            rows = conn.execute(_LIST, (max(1, min(limit, 200)),)).fetchall()
        return [_load(data, version) for data, version in rows]

    def list_between(self, start: float, end: float) -> list[CodingSession]:
        return self._many(_BETWEEN, {"start": start, "end": end})

    def list_live(self) -> list[CodingSession]:
        return self._many(_LIVE, {})

    def _many(self, sql: str, params: dict[str, Any]) -> list[CodingSession]:
        with self._pool.connection() as conn:
            rows = conn.execute(sql, {**params, "fin": sorted(FINISHED_STATUSES)}).fetchall()
        return [_load(data, version) for data, version in rows]

    def patch(
        self,
        session_id: str,
        fields: dict[str, Any],
        *,
        expect_status: frozenset[str] | None = None,
        append_logs: Sequence[str] = (),
        expect_fields: Mapping[str, Any] | None = None,
    ) -> CodingSession:
        from psycopg.types.json import Jsonb

        values = prepare_fields(fields)
        guard = prepare_expect_fields(expect_fields) or {}
        params: dict[str, Any] = {
            "f": Jsonb(values),
            "l": Jsonb([str(line) for line in append_logs]),
            "ts": float(values["updated_at"]),
            "id": session_id,
            "fin": sorted(FINISHED_STATUSES),
            "st": sorted(expect_status) if expect_status is not None else None,
        }
        clauses = []
        defaults = codec_defaults()
        for i, (key, value) in enumerate(sorted(guard.items())):
            params[f"gk{i}"], params[f"gv{i}"] = key, Jsonb(value)
            params[f"gd{i}"] = Jsonb(defaults.get(key))
            clauses.append(_GUARD.format(i=i))
        sql = _PATCH.replace("{guard}", "".join(clauses))  # not format(): '{logs}' is SQL
        with self._pool.connection() as conn:
            row = conn.execute(sql, params).fetchone()
            if row is None:  # zero rows: unknown id, wrong status or a changed field
                current = conn.execute(_GET, (session_id,)).fetchone()
        if row is not None:
            return _load(*row)
        if current is None:
            raise NotFoundError("not found")
        stored = _load(*current)
        if params["st"] is not None and stored.status not in params["st"]:
            raise ConflictError(
                f"session status is {stored.status}, expected one of {params['st']}"
            )
        wrong = changed_fields(stored, guard) or sorted(guard)  # or: changed again since
        raise ConflictError(f"session fields changed: {wrong}")

    def claim(self, session_id: str, *, from_status: str, to_status: str) -> bool:
        params = {"to": to_status, "ts": time.time(), "id": session_id, "from": from_status,
                  "fin": sorted(FINISHED_STATUSES)}
        with self._pool.connection() as conn:
            cur = conn.execute(_CLAIM, params)
            return cur.rowcount == 1

    def new_id(self) -> str:
        return f"code-{uuid.uuid4().hex[:12]}"
