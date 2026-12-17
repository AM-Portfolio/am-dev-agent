"""Session store port — memory or filesystem."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession


class SessionStorePort(Protocol):
    def put(self, session: CodingSession) -> CodingSession: ...

    def get(self, session_id: str) -> CodingSession | None: ...

    def list(self, *, limit: int = 50) -> list[CodingSession]: ...

    def new_id(self) -> str: ...
