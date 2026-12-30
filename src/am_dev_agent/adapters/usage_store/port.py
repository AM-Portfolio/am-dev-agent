"""Usage store port: memory or Postgres."""

from __future__ import annotations

from datetime import date
from typing import Any, Protocol

COUNTS = ("calls", "input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")


class UsageStorePort(Protocol):
    def upsert(self, owner: str, machine: str, rows: list[dict[str, Any]]) -> None:
        """Add or update rows. A count never goes down: a laptop may have pruned old logs."""
        ...

    def list(self, start: date, end: date, *, owner: str | None = None) -> list[dict[str, Any]]:
        """Rows between two days, inclusive; only `owner`'s when given."""
        ...
