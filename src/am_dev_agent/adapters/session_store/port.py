"""Session store port — memory, filesystem or Postgres."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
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

    def list_between(self, start: float, end: float) -> list[CodingSession]:
        """Every run in a finished status whose finished_at (updated_at when it has
        none) is in [start, end). Not capped.
        Read-only records: a store may leave out the large fields (pg does)."""
        ...

    def list_live(self) -> list[CodingSession]:
        """Every run whose status is not finished, "review" included. Not capped.
        Read-only records, like list_between."""
        ...

    def patch(
        self,
        session_id: str,
        fields: dict[str, Any],
        *,
        expect_status: frozenset[str] | None = None,
        append_logs: Sequence[str] = (),
        expect_fields: Mapping[str, Any] | None = None,
    ) -> CodingSession:
        """Atomically set only the named top-level keys and return the updated session.

        expect_fields guards the write like expect_status: every named key (session_to_dict
        form; a missing key counts as None) must currently equal its value, else
        ConflictError. Used as a compare-and-set marker, e.g. op_running for one-shot ops.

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
