"""Idempotency key -> session id: one winner per key, even across processes."""

from __future__ import annotations

from typing import Protocol


class IdempotencyPort(Protocol):
    def get(self, key: str) -> str | None: ...

    def put_if_absent(self, key: str, session_id: str) -> str:
        """Store key -> session_id if the key is new; return whichever id owns the key."""
        ...
