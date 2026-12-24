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

from am_dev_agent.adapters.coding.write_scope import REFUSED, GitRun, docs_push_sha, off_branch_note
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.git_worktree.manager import WorktreeInfo
from am_dev_agent.adapters.repo_source.gitcmd import check_branch_name, check_repo_name
from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("worker.workspace")

GIB = 1024**3
_LOCAL_GIT_TIMEOUT = 30.0
_IN_PROGRESS = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD")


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
    exists = getattr(repo_source, "branch_exists", None)
    if branch and exists is not None and not exists(repo, branch):
        log.info("branch %s not pushed yet session_id=%s; starting from prod", branch, session.id)
        branch = None  # decided before cloning: a new branch is cloned once
    try:
        prepared = repo_source.prepare(repo, dest=dest, branch=branch)
    except BadRequestError as exc:
        if not branch or "not on the remote" not in str(exc):
            raise
        log.info("branch %s not pushed yet session_id=%s; starting from prod", branch, session.id)
        branch = None
        prepared = repo_source.prepare(repo, dest=dest, branch=None)
    # A pushed branch already holds the work; without one, start again from the pinned commit.
    pin = None if branch else session.start_commit
    info = worktrees.create(
        repo=repo,
        session_id=session.id,
        task=session.task,
        slug=session.slug,
        repo_root=prepared.repo_root,
        base_branch=prepared.base_branch,
        **({"base_commit": pin} if pin else {}),
    )
    if session.branch and info.branch != session.branch:
        log.warning(
            "worktree branch %s differs from session branch %s session_id=%s",
            info.branch, session.branch, session.id,
        )
    return info


def push_branch(
    git: Any, worktree: str, branch: str, *, timeout: float, source: str = "HEAD"
) -> bool:
    """Fast-forward push of `source` to origin/<branch>. Never forced; False when rejected."""
    ref = check_branch_name(branch)
    try:
        git.run(
            ["push", "-q", "origin", f"{source}:refs/heads/{ref}"],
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
        """Commit and push when the tree is dirty (or an earlier push failed).

        Skipped while the CLI is mid rebase/merge/cherry-pick or has left the session
        branch: a WIP commit there would record a half-done operation on the wrong ref.
        """
        if not self._safe_to_save(session):
            return None
        sha = self._wip(session, f"wip: {session.slug or session.id} autosave")
        if sha:
            self._unpushed = True
        if self._unpushed:
            self.push(session)
        return sha

    def _safe_to_save(self, session: CodingSession) -> bool:
        try:
            return self._tree_is_safe(session)
        except (BadRequestError, OSError, subprocess.SubprocessError) as exc:
            log.warning("autosave skipped session_id=%s: git check failed: %s", session.id, exc)
            return False

    def _tree_is_safe(self, session: CodingSession) -> bool:
        wt = session.worktree_path
        if not wt or not session.branch:
            return False
        head = self._git.run(
            ["symbolic-ref", "-q", "--short", "HEAD"], cwd=Path(wt), check=False,
            timeout=_LOCAL_GIT_TIMEOUT,
        ).strip()
        if head != session.branch:
            log.info("autosave skipped session_id=%s: HEAD is %r", session.id, head or "detached")
            return False
        git_dir = self._git.run(
            ["rev-parse", "--absolute-git-dir"], cwd=Path(wt), check=False,
            timeout=_LOCAL_GIT_TIMEOUT,
        ).strip()
        busy = [m for m in _IN_PROGRESS if git_dir and (Path(git_dir) / m).exists()]
        if busy:
            log.info("autosave skipped session_id=%s: %s in progress", session.id, busy[0])
            return False
        return True

    def commit(self, session: CodingSession, why: str) -> str | None:
        sha = self._wip(session, f"wip: {session.slug or session.id} {why}")
        if sha:
            self._unpushed = True
        return sha

    def push(self, session: CodingSession) -> bool:
        if session.no_push:
            return True
        if not session.worktree_path or not session.branch:
            return False
        source = "HEAD"
        if session.docs_only:
            source = self._docs_sha(session)
            if source is None:
                if REFUSED not in session.logs:
                    session.logs.append(REFUSED)
                log.warning("%s session_id=%s", REFUSED, session.id)
                return False
        ok = push_branch(
            self._git, session.worktree_path, session.branch, timeout=self._timeout, source=source
        )
        if ok:
            self._unpushed = False
        return ok

    def finish(self, session: CodingSession) -> None:
        """Last commit and push of a run."""
        self.commit(session, "finished")
        # A docs-only CLI may have committed the files itself, leaving nothing for the WIP.
        if self.unpushed or session.docs_only:
            self.push(session)
        if session.docs_only and session.branch:
            # Also when there is nothing to push: the CLI may have committed elsewhere.
            note = off_branch_note(self._runner(session), session.branch)
            if note and note not in session.logs:
                session.logs.append(note)

    def _runner(self, session: CodingSession) -> GitRun:
        def run(args: list[str], *, network: bool = False) -> str:
            limit = self._timeout if network else _LOCAL_GIT_TIMEOUT
            return self._git.run(
                args, cwd=Path(session.worktree_path), network=network, timeout=limit
            )

        return run

    def _docs_sha(self, session: CodingSession) -> str | None:
        return docs_push_sha(self._runner(session), session.branch, session.base_sha)

    def _wip(self, session: CodingSession, message: str) -> str | None:
        limit = {"docs_only": True} if session.docs_only else {}
        return self._commit(session.worktree_path, message, **limit)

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
