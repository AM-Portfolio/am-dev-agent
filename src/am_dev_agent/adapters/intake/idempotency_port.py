"""Idempotency key -> session id: one winner per key, even across processes."""

from __future__ import annotations

from typing import Protocol


class IdempotencyPort(Protocol):
    def get(self, key: str) -> str | None: ...

    def put_if_absent(self, key: str, session_id: str) -> str:
        """Store key -> session_id if the key is new; return whichever id owns the key."""
        ...

    def replace_if(self, key: str, old_session_id: str, new_session_id: str) -> str:
        """Re-point a key whose owner is old_session_id (e.g. lost in a restart).

        Conditional, so concurrent replacers agree on one winner, which is returned.
        """
        ...
