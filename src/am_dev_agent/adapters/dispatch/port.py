"""DispatcherPort: start the process that runs a session, a mirror refresh or a one-shot op.

inprocess runs it in the API process (today's behavior); k8s launches a Kubernetes Job.
Every launch must be idempotent: several API replicas may dispatch the same work.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession


class DispatcherPort(Protocol):
    def launch(self, session: CodingSession) -> None: ...

    def launch_mirror(self, repo: str) -> None: ...

    def launch_op(self, op: str, session_id: str, attempt: int = 0) -> None:
        """attempt: the session's op_seq; part of the Job name so each attempt is its own Job."""
        ...
