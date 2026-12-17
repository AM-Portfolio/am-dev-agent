"""The worker's checkout: prepare it, save it (WIP commit + push), report changed files.

The pod's disk is thrown away when the Job ends, so the pushed session branch is the
only durable copy of the work. Pushes use the repo source's GitRunner (token through
its askpass helper only) and are never forced: a rejected push is logged and retried at
the next save, and never overwrites someone else's commits.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.git_worktree.manager import WorktreeInfo
from am_dev_agent.adapters.repo_source.gitcmd import check_branch_name, check_repo_name
from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("worker.workspace")

GIB = 1024**3


def free_bytes(path: Path) -> int:
    """Free bytes on the filesystem holding `path` (or its nearest existing parent)."""
    probe = Path(path)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def prepare_workspace(
    session: CodingSession, *, repo_source: Any, worktrees: Any, root: Path
) -> WorktreeInfo:
    """Checkout of the repo plus the session worktree on the session branch.

    The pushed session branch is used when the remote has it (a resume, or a later
    session on the same piece of work); otherwise the branch starts from production.
    """
    repo = check_repo_name(session.repo or "")
    dest = Path(root) / "_src" / repo
    branch = session.branch or None
    try:
        prepared = repo_source.prepare(repo, dest=dest, branch=branch)
    except BadRequestError as exc:
        if not branch or "not on the remote" not in str(exc):
            raise
        log.info("branch %s not pushed yet session_id=%s; starting from prod", branch, session.id)
        prepared = repo_source.prepare(repo, dest=dest, branch=None)
    info = worktrees.create(
        repo=repo,
        session_id=session.id,
        task=session.task,
        slug=session.slug,
        repo_root=prepared.repo_root,
        base_branch=prepared.base_branch,
    )
    if session.branch and info.branch != session.branch:
        log.warning(
            "worktree branch %s differs from session branch %s session_id=%s",
            info.branch, session.branch, session.id,
        )
    return info


def push_branch(git: Any, worktree: str, branch: str, *, timeout: float) -> bool:
    """Fast-forward push of HEAD to origin/<branch>. Never forced; False when rejected."""
    ref = check_branch_name(branch)
    try:
        git.run(
            ["push", "-q", "origin", f"HEAD:refs/heads/{ref}"],
            cwd=Path(worktree),
            network=True,
            timeout=timeout,
        )
        return True
    except (BadRequestError, OSError, subprocess.SubprocessError) as exc:
        log.warning("push of %s failed (kept local, retried at next save): %s", ref, exc)
        return False


class WorkspaceSaver:
    """WIP commit + push of the session branch, and the changed-files scan."""

    def __init__(
        self,
        *,
        git: Any,
        tracker: Any,
        wip_commit: Callable[[str | None, str], str | None],
        push_timeout: float,
    ) -> None:
        self._git = git
        self._tracker = tracker
        self._commit = wip_commit
        self._timeout = push_timeout
        self._unpushed = False  # a commit exists that the remote has not got yet

    @property
    def unpushed(self) -> bool:
        return self._unpushed

    def autosave(self, session: CodingSession) -> str | None:
        """Commit and push when the tree is dirty (or an earlier push failed)."""
        sha = self._commit(
            session.worktree_path, f"wip: {session.slug or session.id} autosave"
        )
        if sha:
            self._unpushed = True
        if self._unpushed:
            self.push(session)
        return sha

    def commit(self, session: CodingSession, why: str) -> str | None:
        sha = self._commit(session.worktree_path, f"wip: {session.slug or session.id} {why}")
        if sha:
            self._unpushed = True
        return sha

    def push(self, session: CodingSession) -> bool:
        if not session.worktree_path or not session.branch:
            return False
        ok = push_branch(self._git, session.worktree_path, session.branch, timeout=self._timeout)
        if ok:
            self._unpushed = False
        return ok

    def refresh_changes(self, session: CodingSession) -> None:
        """changed_files / touched_symbols / touched_contracts from the branch diff."""
        if not session.worktree_path:
            return
        try:
            changes = self._tracker.scan(
                worktree_path=session.worktree_path, base_sha=session.base_sha
            )
        except Exception:  # noqa: BLE001 - a scan failure must not stop the session
            log.warning("change scan failed session_id=%s", session.id, exc_info=True)
            return
        session.changed_files = list(changes.files)
        session.touched_symbols = list(changes.symbols)
        session.touched_contracts = list(changes.contracts)
