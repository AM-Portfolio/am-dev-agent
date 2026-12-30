"""Field-patch rules shared by every session store (validation, status guard, apply)."""

from __future__ import annotations

import time
from dataclasses import fields as dc_fields
from functools import lru_cache
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from am_dev_agent.shared.errors import ConflictError

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession


FINISHED_STATUSES = frozenset(
    {"coding_done", "completed", "failed", "cancelled", "checks_failed", "unavailable"}
)


def finished_between(session: CodingSession, start: float, end: float) -> bool:
    """list_between for one record."""
    if session.status not in FINISHED_STATUSES:
        return False
    at = session.finished_at if session.finished_at is not None else session.updated_at
    return start <= at < end


def stamp_finished(session: CodingSession, now: float) -> None:
    """Set finished_at the first time a run is stored finished. No source: an old row."""
    if session.status in FINISHED_STATUSES and session.finished_at is None and session.source:
        session.finished_at = now


@lru_cache(maxsize=1)
def patchable_keys() -> frozenset[str]:
    from am_dev_agent.adapters.coding.base import CodingSession  # base imports the memory store

    # logs only grow, through append_logs; id / version / created_at never change.
    return frozenset(f.name for f in dc_fields(CodingSession)) - {
        "id", "version", "created_at", "logs"
    }


def prepare_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Validate keys (snake_case, as session_to_dict writes them); always stamp updated_at.

    "logs" is rejected: send new lines through patch(append_logs=...) so concurrent
    writers never overwrite each other's lines.
    """
    bad = sorted(set(fields) - patchable_keys())
    if bad:
        raise ValueError(f"cannot patch session keys: {bad}")
    out = dict(fields)
    out.setdefault("updated_at", time.time())
    return out


def check_status(current: str, expect_status: frozenset[str] | None) -> None:
    if expect_status is not None and current not in expect_status:
        raise ConflictError(f"session status is {current}, expected one of {sorted(expect_status)}")


def prepare_expect_fields(expect_fields: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Validate the keys of an expect_fields guard (same names patch accepts)."""
    if expect_fields is None:
        return None
    bad = sorted(set(expect_fields) - patchable_keys())
    if bad:
        raise ValueError(f"cannot guard on session keys: {bad}")
    return dict(expect_fields)


@lru_cache(maxsize=1)
def codec_defaults() -> dict[str, Any]:
    """What the codec reads for a key missing from a stored document (rows written before
    a field existed). Derived from the codec itself, so a guard and a load always agree."""
    from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict

    blank = session_to_dict(session_from_dict({"id": "-", "backend": "-", "task": "-", "status": "-"}))
    return {k: blank.get(k) for k in patchable_keys()}


def changed_fields(stored: CodingSession, expect_fields: dict[str, Any]) -> list[str]:
    """Keys whose current value (session_to_dict form, codec defaults applied) differs."""
    from am_dev_agent.adapters.session_store.codec import session_to_dict

    current = session_to_dict(stored)
    return sorted(k for k, v in expect_fields.items() if current.get(k) != v)


def check_fields(stored: CodingSession, expect_fields: dict[str, Any] | None) -> None:
    """ConflictError unless every named key currently equals its expected value."""
    if not expect_fields:
        return
    wrong = changed_fields(stored, expect_fields)
    if wrong:
        raise ConflictError(f"session fields changed: {wrong}")


def apply_fields(
    stored: CodingSession, fields: dict[str, Any], append_logs: Sequence[str] = ()
) -> CodingSession:
    """Set only the named keys on the stored object (in place), extend logs, bump version."""
    from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict

    fresh = session_from_dict({**session_to_dict(stored), **fields})
    for key in fields:
        setattr(stored, key, getattr(fresh, key))
    stored.logs.extend(str(line) for line in append_logs)  # in place: keeps pump appends
    stamp_finished(stored, stored.updated_at)
    stored.version += 1
    return stored


def apply_claim(stored: CodingSession | None, from_status: str, to_status: str) -> bool:
    if stored is None or stored.status != from_status:
        return False
    stored.status = to_status
    stored.updated_at = time.time()
    stamp_finished(stored, stored.updated_at)
    stored.version += 1
    return True
