"""Checkpoint store port: one JSON document per session, last write wins."""

from __future__ import annotations

from typing import Any, Protocol


class CheckpointStorePort(Protocol):
    def write(self, session_id: str, data: dict[str, Any]) -> None: ...

    def read(self, session_id: str) -> dict[str, Any] | None: ...
