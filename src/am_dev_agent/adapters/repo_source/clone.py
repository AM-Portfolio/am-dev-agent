"""CloneRepoSource: plain shallow, blobless clone straight from the remote (the fallback).

No local store, so it is always available and always current.
"""

from __future__ import annotations

import time
from pathlib import Path

from am_dev_agent.adapters.repo_source.gitcmd import (
    GitRunner,
    check_branch_name,
    check_repo_name,
    log,
    remote_url,
)
from am_dev_agent.adapters.repo_source.port import (
    PreparedRepo,
    check_dest,
    checkout_prepared,
    choose_prod_branch,
    clear_dir,
    ls_remote_heads,
    remove_tree,
)
from am_dev_agent.shared import config
from am_dev_agent.shared.errors import BadRequestError


class CloneRepoSource:
    def __init__(
        self,
        *,
        base_url: str | None = None,
        prod_branches: list[str] | None = None,
        depth: int = 50,
        git: GitRunner | None = None,
    ) -> None:
        self.base_url = config.git_base_url() if base_url is None else base_url
        self.prod_branches = prod_branches or config.prod_branches()
        self.depth = max(1, depth)
        self.git = git or GitRunner()

    def has(self, repo: str) -> bool:
        check_repo_name(repo)
        return True  # the remote is the source; prepare reports a missing repo

    def age_sec(self, repo: str) -> float | None:
        check_repo_name(repo)
        return 0.0  # every prepare reads the remote directly

    def refresh(self, repo: str) -> str:
        url = remote_url(self.base_url, repo)
        heads = ls_remote_heads(self.git, url)
        prod = choose_prod_branch(heads, self.prod_branches, repo=repo)
        return heads[prod]

    def branch_exists(self, repo: str, branch: str) -> bool:
        """Whether the remote has `branch` (one ls-remote; lets a caller avoid a second clone)."""
        return check_branch_name(branch) in ls_remote_heads(self.git, remote_url(self.base_url, repo))

    def prepare(self, repo: str, *, dest: Path, branch: str | None = None) -> PreparedRepo:
        url = remote_url(self.base_url, repo)
        heads = ls_remote_heads(self.git, url)
        prod = choose_prod_branch(heads, self.prod_branches, repo=repo)
        wanted = [prod]
        if branch:
            branch = check_branch_name(branch)
            if branch not in heads:
                raise BadRequestError(f"branch {branch} is not on the remote")
            if branch != prod:
                wanted.append(branch)
        dest = check_dest(Path(dest))
        created = not dest.exists()
        started = time.monotonic()
        try:
            self.git.run(["init", "-q", str(dest)], cwd=dest.parent)
            self.git.run(["remote", "add", "origin", url], cwd=dest)
            self.git.run(
                [
                    "fetch",
                    "-q",
                    "--no-tags",
                    "--filter=blob:none",
                    f"--depth={self.depth}",
                    "origin",
                    *[f"+refs/heads/{b}:refs/remotes/origin/{b}" for b in wanted],
                ],
                cwd=dest,
                network=True,
            )
            prepared = checkout_prepared(self.git, dest, prod=prod, branch=branch)
        except Exception:
            if created:
                remove_tree(dest)
            else:
                clear_dir(dest)
            raise
        log.info(
            "clone prepare repo=%s dest=%s branch=%s base=%s base_sha=%s took_ms=%d",
            repo,
            prepared.repo_root,
            branch or prod,
            prod,
            prepared.base_sha[:12],
            (time.monotonic() - started) * 1000,
        )
        return prepared
