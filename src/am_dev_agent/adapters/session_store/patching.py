"""Field-patch rules shared by every session store (validation, status guard, apply)."""

from __future__ import annotations

import time
from dataclasses import fields as dc_fields
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from am_dev_agent.shared.errors import ConflictError

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession


@lru_cache(maxsize=1)
def patchable_keys() -> frozenset[str]:
    from am_dev_agent.adapters.coding.base import CodingSession  # base imports the memory store

    return frozenset(f.name for f in dc_fields(CodingSession)) - {"id", "version"}


def prepare_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Validate keys (snake_case, as session_to_dict writes them); always stamp updated_at."""
    bad = sorted(set(fields) - patchable_keys())
    if bad:
        raise ValueError(f"cannot patch session keys: {bad}")
    out = dict(fields)
    out.setdefault("updated_at", time.time())
    return out


def check_status(current: str, expect_status: frozenset[str] | None) -> None:
    if expect_status is not None and current not in expect_status:
        raise ConflictError(f"session status is {current}, expected one of {sorted(expect_status)}")


def apply_fields(stored: CodingSession, fields: dict[str, Any]) -> CodingSession:
    """Set only the named keys on the stored object (in place) and bump its version."""
    from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict

    fresh = session_from_dict({**session_to_dict(stored), **fields})
    for key in fields:
        setattr(stored, key, getattr(fresh, key))
    stored.version += 1
    return stored


def apply_claim(stored: CodingSession | None, from_status: str, to_status: str) -> bool:
    if stored is None or stored.status != from_status:
        return False
    stored.status = to_status
    stored.updated_at = time.time()
    stored.version += 1
    return True
