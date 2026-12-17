"""Idle worktree reclaim for unmerged / orphan wt-* dirs."""

from __future__ import annotations

import time
from pathlib import Path

from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.session_store.port import SessionStorePort
from am_dev_agent.shared.config import worktree_idle_days, workspace_root
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("git_worktree.retention")


def reclaim_idle_worktrees(
    *,
    store: SessionStorePort,
    worktrees: GitWorktreeManager,
    root: Path | None = None,
    idle_days: int | None = None,
) -> list[str]:
    """Remove wt-* dirs with no active session, or sessions idle past retention."""
    base = root or workspace_root()
    days = idle_days if idle_days is not None else worktree_idle_days()
    cutoff = time.time() - days * 86400
    active_paths = {
        s.worktree_path
        for s in store.list(limit=200)
        if s.worktree_path
        and s.status not in {"cancelled", "completed", "unavailable"}
        and s.merge_state != "merged"
    }
    removed: list[str] = []
    if not base.is_dir():
        return removed
    for repo_dir in base.iterdir():
        if not repo_dir.is_dir():
            continue
        for wt in repo_dir.glob("wt-*"):
            if not wt.is_dir():
                continue
            path = str(wt.resolve())
            if path in active_paths:
                # Still owned — only reclaim if session is stale idle
                continue
            try:
                mtime = wt.stat().st_mtime
            except OSError:
                continue
            if mtime > cutoff and path in {
                s.worktree_path for s in store.list(limit=200) if s.worktree_path
            }:
                # Recently touched and still referenced — skip
                continue
            # Orphan or aged unreferenced
            try:
                log.info(
                    "reclaim worktree path=%s repo=%s idle_days=%s",
                    path,
                    repo_dir.name,
                    days,
                )
                worktrees.remove(repo_root=str(repo_dir), worktree_path=path)
                removed.append(path)
            except Exception as exc:  # noqa: BLE001 — best-effort reclaim
                log.warning("reclaim failed path=%s err=%s", path, exc)
                continue
    if removed:
        log.info("reclaim done removed=%s", len(removed))
    return removed
