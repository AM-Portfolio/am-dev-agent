"""MirrorRepoSource: a bare repo per repo on the VPS holding only the production branch.

Workers clone with --reference-if-able so the bulk of objects is borrowed from the
mirror (alternates) and only the delta comes over the network; origin stays the real
remote so pushes go there. The mirror never deletes objects (gc.auto=0,
gc.pruneExpire=never), so a borrowed object survives upstream force-pushes.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

from am_dev_agent.adapters.repo_source.gitcmd import (
    GitRunner,
    check_repo_name,
    log,
    remote_url,
)
from am_dev_agent.adapters.repo_source.port import (
    PreparedRepo,
    check_dest,
    checkout_prepared,
    choose_prod_branch,
    ls_remote_heads,
    remove_tree,
)
from am_dev_agent.shared import config

STAMP = "dev-agent-refreshed"


class MirrorRepoSource:
    def __init__(
        self,
        *,
        root: Path | None = None,
        base_url: str | None = None,
        prod_branches: list[str] | None = None,
        max_age_sec: float | None = None,
        git: GitRunner | None = None,
    ) -> None:
        self.root = Path(root) if root is not None else config.mirror_root()
        self.base_url = config.git_base_url() if base_url is None else base_url
        self.prod_branches = prod_branches or config.prod_branches()
        self.max_age_sec = config.mirror_max_age_sec() if max_age_sec is None else max_age_sec
        self.git = git or GitRunner()

    def mirror_path(self, repo: str) -> Path:
        return self.root / f"{check_repo_name(repo)}.git"

    def mirrored_repos(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(
            p.name[: -len(".git")]
            for p in self.root.iterdir()
            if p.is_dir() and p.name.endswith(".git") and (p / "HEAD").is_file()
        )

    def has(self, repo: str) -> bool:
        path = self.mirror_path(repo)
        return (path / "HEAD").is_file() and (path / STAMP).is_file()

    def age_sec(self, repo: str) -> float | None:
        try:
            stamp = float((self.mirror_path(repo) / STAMP).read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None
        return max(0.0, time.time() - stamp)

    def refresh(self, repo: str) -> str:
        path = self.mirror_path(repo)
        url = remote_url(self.base_url, repo)
        started = time.monotonic()
        if not (path / "HEAD").is_file():
            self.root.mkdir(parents=True, exist_ok=True)
            self.git.run(["init", "-q", "--bare", str(path)], cwd=self.root)
            log.info("mirror create repo=%s path=%s", repo, path)
        for key, value in (
            ("gc.auto", "0"),
            ("gc.pruneExpire", "never"),
            ("maintenance.auto", "false"),
            ("remote.origin.url", url),
        ):
            self.git.run(["config", key, value], cwd=path)
        prod = choose_prod_branch(ls_remote_heads(self.git, url), self.prod_branches, repo=repo)
        self.git.run(
            ["fetch", "-q", "--no-tags", "origin", f"+refs/heads/{prod}:refs/heads/{prod}"],
            cwd=path,
            network=True,
        )
        self.git.run(["symbolic-ref", "HEAD", f"refs/heads/{prod}"], cwd=path)
        # Hold only the production branch (objects of dropped refs stay: no prune).
        for ref in self.git.run(["for-each-ref", "--format=%(refname)", "refs/heads"], cwd=path).split():
            if ref != f"refs/heads/{prod}":
                self.git.run(["update-ref", "-d", ref], cwd=path)
        sha = self.git.run(["rev-parse", f"refs/heads/{prod}"], cwd=path)
        tmp = path / f"{STAMP}.tmp"
        tmp.write_text(f"{time.time():.3f}\n", encoding="utf-8")
        os.replace(tmp, path / STAMP)
        log.info(
            "mirror refresh repo=%s branch=%s sha=%s took_ms=%d",
            repo,
            prod,
            sha[:12],
            (time.monotonic() - started) * 1000,
        )
        return sha

    def prepare(self, repo: str, *, dest: Path, branch: str | None = None) -> PreparedRepo:
        url = remote_url(self.base_url, repo)
        age = self.age_sec(repo)
        if age is None or age > self.max_age_sec:
            self.refresh(repo)
        dest = check_dest(Path(dest))
        created = not dest.exists()
        try:
            self.git.run(
                [
                    "clone",
                    "-q",
                    "--no-checkout",
                    "--reference-if-able",
                    str(self.mirror_path(repo)),
                    url,
                    str(dest),
                ],
                cwd=dest.parent,
                network=True,
            )
            heads = [
                name
                for name in self.git.run(
                    ["for-each-ref", "--format=%(refname:lstrip=3)", "refs/remotes/origin"],
                    cwd=dest,
                ).split()
                if name != "HEAD"
            ]
            prod = choose_prod_branch(heads, self.prod_branches, repo=repo)
            prepared = checkout_prepared(self.git, dest, prod=prod, branch=branch)
        except Exception:
            if created:
                remove_tree(dest)
            raise
        log.info(
            "mirror prepare repo=%s dest=%s branch=%s base=%s base_sha=%s",
            repo,
            prepared.repo_root,
            branch or prod,
            prod,
            prepared.base_sha[:12],
        )
        return prepared
