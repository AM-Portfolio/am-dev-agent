"""A new session for remote execution: `queued`, with its branch named, no local worktree.

The CLI runs in a worker image, so the API neither probes the CLI nor creates a
worktree; the worker prepares the checkout and the branch named here (Task 9).
"""

from __future__ import annotations

import time

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.git_worktree.naming import branch_for, derive_slug, kind_for
from am_dev_agent.shared.config import hub_sse_url


def new_remote_session(
    *,
    session_id: str,
    backend: str,
    task: str,
    requester: str,
    repo: str | None,
    slug: str | None,
) -> CodingSession:
    kind = kind_for(task)
    work_slug = derive_slug(task, slug, kind=kind)
    now = time.time()
    return CodingSession(
        id=session_id,
        backend=backend,
        task=task,
        status="queued",
        requester=requester,
        created_at=now,
        updated_at=now,
        repo=repo,
        slug=work_slug,
        branch=branch_for(kind, work_slug) if repo else None,
        logs=[
            f"Hub-only MCP: {hub_sse_url() or 'disabled in this env'}",
            f"Task: {task}",
        ],
    )
