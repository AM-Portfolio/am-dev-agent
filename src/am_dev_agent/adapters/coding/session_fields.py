"""Turn an in-memory edit of a session into a store.patch() field dict.

Callers edit a draft copy (never the object the store handed out, which memory and fs
stores share), then patch only the keys that changed, in session_to_dict form.
"""

from __future__ import annotations

from typing import Any

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict


def draft(session: CodingSession) -> CodingSession:
    """Deep copy through the codec, so edits do not touch the stored object."""
    return session_from_dict(session_to_dict(session))


def changes(before: CodingSession, after: CodingSession) -> dict[str, Any]:
    old, new = session_to_dict(before), session_to_dict(after)
    return {k: v for k, v in new.items() if k not in ("id", "version") and old.get(k) != v}
