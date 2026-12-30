"""Work item store port — memory or Postgres."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from am_dev_agent.adapters.workflow.model import WorkItem


class WorkItemStorePort(Protocol):
    def get(self, work_id: str) -> WorkItem | None: ...

    def get_by_key(self, repo: str, slug: str) -> WorkItem | None: ...

    def put(self, item: WorkItem) -> WorkItem:
        """Compare-and-swap on `version`; returns a copy stored at version + 1.

        version 0 means a new item: it is inserted, and ConflictError is raised when
        its id or its (repo, slug) is already used. Otherwise the stored version must
        equal item.version, else ConflictError. The input item is not mutated.
        """
        ...

    def list(self, *, limit: int = 50) -> list[WorkItem]:
        """Newest first (created_at), limit clamped to 1..200."""
        ...

    def get_many(self, ids: list[str]) -> list[WorkItem]:
        """The items that exist, each once, in no set order; unknown ids are skipped."""
        ...

    def list_open(self) -> list[WorkItem]:
        """Every item without finished_at. Not capped."""
        ...

    def list_updated_since(self, ts: float) -> list[WorkItem]:
        """Every item with updated_at >= ts. Not capped."""
        ...
