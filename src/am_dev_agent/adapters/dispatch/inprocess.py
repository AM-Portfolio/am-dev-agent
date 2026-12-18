"""Run work inside the API process: today's spawn path, mirror refresh and ops inline."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.shared.logging_setup import get_logger

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession

log = get_logger("dispatch.inprocess")


class InProcessDispatcher:
    def __init__(
        self,
        *,
        runtime: Any,
        repo_source: Any | None = None,
        ops: Mapping[str, Callable[[str], None]] | None = None,
    ) -> None:
        self._runtime = runtime
        self._repo_source = repo_source
        self._ops = dict(ops or {})

    def launch(self, session: CodingSession) -> None:
        log.info("inprocess launch session_id=%s backend=%s", session.id, session.backend)
        self._runtime.spawn(session)

    def launch_mirror(self, repo: str) -> None:
        if self._repo_source is None:
            raise BadRequestError("no repo source configured for mirror refresh")
        log.info("inprocess mirror refresh repo=%s", repo)
        self._repo_source.refresh(repo)  # creates the mirror when missing

    def launch_op(self, op: str, session_id: str, attempt: int = 0) -> None:
        handler = self._ops.get(op)
        if handler is None:
            raise BadRequestError(f"unknown op: {op}")
        log.info("inprocess op=%s session_id=%s attempt=%s", op, session_id, attempt)
        handler(session_id)
