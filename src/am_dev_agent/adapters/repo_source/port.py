"""RepoSourcePort: where a worker gets a checkout of a repo's production branch.

A new store (a third-party git cloud, an object-store bundle) is one more class behind
this port plus one DEV_AGENT_REPO_SOURCE value; the worker does not change.
"""

from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from am_dev_agent.adapters.repo_source.gitcmd import GitRunner, check_branch_name
from am_dev_agent.shared.errors import BadRequestError


@dataclass(frozen=True)
class PreparedRepo:
    """A checkout ready for GitWorktreeManager.create(repo_root=..., base_branch=...).

    repo_root is always on the production branch (base_branch at base_sha), also on
    resume: the pushed branch is then a local branch tracking origin/<branch> that is
    NOT checked out, so the manager can attach the session worktree to it.
    """

    repo_root: Path
    base_branch: str  # production branch actually used, e.g. "main" or "master"
    base_sha: str


@runtime_checkable
class RepoSourcePort(Protocol):
    def has(self, repo: str) -> bool: ...  # repo is available from this source

    def refresh(self, repo: str) -> str: ...  # update the source; returns prod-branch sha

    def prepare(self, repo: str, *, dest: Path, branch: str | None = None) -> PreparedRepo: ...

    def age_sec(self, repo: str) -> float | None: ...  # since last refresh, None if never


def choose_prod_branch(heads: object, candidates: list[str], *, repo: str) -> str:
    """First candidate that exists among the remote heads. Never uses origin/HEAD."""
    names = set(heads)  # type: ignore[call-overload]
    for name in candidates:
        if name in names:
            return name
    raise BadRequestError(
        f"no production branch for {repo}: none of {', '.join(candidates)} exists on the remote"
    )


def ls_remote_heads(git: GitRunner, url: str) -> dict[str, str]:
    out = git.run(["ls-remote", "--heads", url], network=True)
    heads: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            heads[ref[len("refs/heads/") :]] = sha.strip()
    return heads


def check_dest(dest: Path) -> Path:
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise BadRequestError(f"prepare destination {dest} is not empty")
    dest.parent.mkdir(parents=True, exist_ok=True)
    return dest


def checkout_prepared(
    git: GitRunner, dest: Path, *, prod: str, branch: str | None
) -> PreparedRepo:
    """Check out the production branch; on resume also create local `branch` (not checked out)."""
    base_sha = git.run(["rev-parse", f"refs/remotes/origin/{prod}"], cwd=dest)
    resume = check_branch_name(branch) if branch else None
    if resume and not git.run(
        ["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{resume}"],
        cwd=dest,
        check=False,
    ):
        raise BadRequestError(f"branch {resume} is not on the remote")
    git.run(["checkout", "-q", "-B", prod, "--track", f"origin/{prod}"], cwd=dest)
    if resume and resume != prod:
        git.run(["branch", "-q", "-f", "--track", resume, f"origin/{resume}"], cwd=dest)
    return PreparedRepo(repo_root=dest.resolve(), base_branch=prod, base_sha=base_sha)


def clear_dir(path: Path) -> None:
    """Empty a directory that existed (empty) before a failed prepare, keeping it."""
    for child in Path(path).iterdir() if Path(path).is_dir() else []:
        if child.is_dir() and not child.is_symlink():
            remove_tree(child)
        else:
            child.unlink()


def remove_tree(path: Path) -> None:
    def _onerror(func, p, _exc):  # git marks pack files read-only on Windows
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if Path(path).exists():
        shutil.rmtree(path, onerror=_onerror)
