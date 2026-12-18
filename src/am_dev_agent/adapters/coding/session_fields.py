"""Turn an in-memory edit of a session into store.patch() arguments.

Memory and fs stores hand out the live object and patch it in place, so a caller must
not diff against that object later: another writer may have changed it meanwhile.
draft() therefore returns an editable copy plus a frozen snapshot taken at the same
moment; delta() diffs the edit against the snapshot, so only what the caller itself
changed is written, and new log lines become append_logs.
"""

from __future__ import annotations

import copy
from typing import Any

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict

Snapshot = dict[str, Any]


def draft(session: CodingSession) -> tuple[CodingSession, Snapshot]:
    """(editable deep copy, snapshot of the same state) — edits never touch the store's object."""
    snap = copy.deepcopy(session_to_dict(session))  # no references into the live object
    return session_from_dict(copy.deepcopy(snap)), snap


def delta(snapshot: Snapshot, after: CodingSession) -> tuple[dict[str, Any], list[str]]:
    """(fields the caller changed, log lines the caller appended)."""
    new = session_to_dict(after)
    old_logs, new_logs = list(snapshot.get("logs") or []), list(new["logs"])
    if new_logs[: len(old_logs)] != old_logs:
        raise ValueError("logs may only be appended to")
    fields = {
        k: v
        for k, v in new.items()
        if k not in ("id", "version", "logs", "created_at") and snapshot.get(k) != v
    }
    return fields, new_logs[len(old_logs):]
