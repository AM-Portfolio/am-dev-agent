"""Session store port — memory, filesystem or Postgres."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession


class SessionStorePort(Protocol):
    def put(self, session: CodingSession) -> CodingSession:
        """Write the whole record and bump its version (also on the first write).

        On pg an existing row is compare-and-swap on `version` and raises
        ConflictError when stale (including a second "new" object with a used id);
        memory and fs never raise it.
        """
        ...

    def get(self, session_id: str) -> CodingSession | None: ...

    def list(self, *, limit: int = 50) -> list[CodingSession]: ...

    def patch(
        self,
        session_id: str,
        fields: dict[str, Any],
        *,
        expect_status: frozenset[str] | None = None,
        append_logs: Sequence[str] = (),
    ) -> CodingSession:
        """Atomically set only the named top-level keys and return the updated session.

        append_logs is added to the end of the current logs in the same atomic step;
        "logs" itself (and id, version, created_at) cannot be set through fields.

        Keys and values are in session_to_dict form (snake_case; nested objects such as
        pending_prompt and session_policy as their serialized dicts). updated_at is
        stamped when absent. Raises NotFoundError for an unknown id, ConflictError when
        expect_status is given and the current status is not in it, ValueError for
        unknown or immutable keys.
        """
        ...

    def claim(self, session_id: str, *, from_status: str, to_status: str) -> bool:
        """Atomic compare-and-set of status; True only for the caller that changed it."""
        ...

    def new_id(self) -> str: ...
