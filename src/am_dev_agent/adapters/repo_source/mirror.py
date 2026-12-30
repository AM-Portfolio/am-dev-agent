"""MirrorRepoSource: a bare repo per repo on the VPS holding only the production branch.

Workers clone with --reference-if-able so the bulk of objects is borrowed from the
mirror (alternates) and only the delta comes over the network; origin stays the real
remote so pushes go there. The mirror never deletes objects (gc.auto=0,
gc.pruneExpire=never), so a borrowed object survives upstream force-pushes.

Create and refresh run under an exclusive per-mirror lock (a thread lock plus an OS
file lock on <root>/<repo>.git.lock), so many workers going stale together and the
refresher Job do one refresh, not N racing ones.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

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

STAMP = "dev-agent-refreshed"
PREPARE_LOCK_WAIT_SEC = 120.0  # then prepare proceeds on the existing (stale) mirror
REFRESH_LOCK_WAIT_SEC = 900.0  # an explicit refresh waits for a long fetch to finish

_THREAD_LOCKS: dict[str, threading.Lock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


class MirrorLockTimeout(BadRequestError):
    pass


def _try_lock(fh: IO[bytes]) -> None:
    """Non-blocking exclusive lock; raises OSError when another holder has it."""
    if os.name == "nt":
        import msvcrt

        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fh: IO[bytes]) -> None:
    if os.name == "nt":
        import msvcrt

        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@contextmanager
def mirror_lock(mirror_path: Path, *, timeout: float) -> Iterator[None]:
    """Exclusive across threads and processes; MirrorLockTimeout after `timeout` seconds."""
    mirror_path = Path(mirror_path)
    key = str(mirror_path.resolve())
    deadline = time.monotonic() + max(0.0, timeout)
    with _THREAD_LOCKS_GUARD:
        tlock = _THREAD_LOCKS.setdefault(key, threading.Lock())
    if not tlock.acquire(timeout=max(0.0, timeout)):
        raise MirrorLockTimeout(f"mirror lock busy: {mirror_path.name}")
    try:
        lock_file = mirror_path.with_name(mirror_path.name + ".lock")
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_file, "a+b") as fh:
            while True:
                try:
                    _try_lock(fh)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise MirrorLockTimeout(f"mirror lock busy: {mirror_path.name}") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                _unlock(fh)
    finally:
        tlock.release()


class MirrorRepoSource:
    def __init__(
        self,
        *,
        root: Path | None = None,
        base_url: str | None = None,
        prod_branches: list[str] | None = None,
        max_age_sec: float | None = None,
        lock_wait_sec: float = PREPARE_LOCK_WAIT_SEC,
        git: GitRunner | None = None,
    ) -> None:
        self.root = Path(root) if root is not None else config.mirror_root()
        self.base_url = config.git_base_url() if base_url is None else base_url
        self.prod_branches = prod_branches or config.prod_branches()
        self.max_age_sec = config.mirror_max_age_sec() if max_age_sec is None else max_age_sec
        self.lock_wait_sec = lock_wait_sec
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

    def is_empty(self, repo: str) -> bool:
        """A mirror on disk that never completed a refresh and holds no refs."""
        return (self.mirror_path(repo) / "HEAD").is_file() and self._holds_nothing(repo)

    def _holds_nothing(self, repo: str) -> bool:
        path = self.mirror_path(repo)
        if (path / STAMP).is_file():
            return False
        return not self.git.run(["for-each-ref", "--count=1"], cwd=path, check=False)

    def age_sec(self, repo: str) -> float | None:
        try:
            stamp = float((self.mirror_path(repo) / STAMP).read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None
        return max(0.0, time.time() - stamp)

    def _stale(self, repo: str) -> bool:
        age = self.age_sec(repo)
        return age is None or age > self.max_age_sec

    def refresh(self, repo: str) -> str:
        with mirror_lock(self.mirror_path(repo), timeout=max(self.lock_wait_sec, REFRESH_LOCK_WAIT_SEC)):
            return self._refresh_locked(repo)

    def _ensure_config(self, path: Path, url: str) -> None:
        for key, value in (
            ("gc.auto", "0"),
            ("gc.pruneExpire", "never"),
            ("maintenance.auto", "false"),
            ("remote.origin.url", url),
        ):
            if self.git.run(["config", "--get", key], cwd=path, check=False) != value:
                self.git.run(["config", key, value], cwd=path)

    def _create(self, path: Path, url: str) -> None:
        """Build the bare repo beside its final path, then move it into place."""
        self.root.mkdir(parents=True, exist_ok=True)
        if path.exists():  # leftover without HEAD from a crashed create
            remove_tree(path)
        tmp = self.root / f".{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        try:
            self.git.run(["init", "-q", "--bare", str(tmp)], cwd=self.root)
            self._ensure_config(tmp, url)
            os.replace(tmp, path)
        except Exception:
            remove_tree(tmp)
            raise
        log.info("mirror create path=%s", path)

    def _refresh_locked(self, repo: str) -> str:
        """Refresh; the caller holds mirror_lock for this repo. A failure never leaves
        an empty mirror behind."""
        try:
            return self._fetch_locked(repo)
        except Exception:
            path = self.mirror_path(repo)
            try:
                if path.is_dir() and self._holds_nothing(repo):
                    remove_tree(path)
                    log.info("mirror removed empty path=%s", path)
            except Exception:  # the refresh error is the one to report
                log.warning("could not remove empty mirror path=%s", path, exc_info=True)
            raise

    def _fetch_locked(self, repo: str) -> str:
        path = self.mirror_path(repo)
        url = remote_url(self.base_url, repo)
        started = time.monotonic()
        if not (path / "HEAD").is_file():
            self._create(path, url)
        else:
            self._ensure_config(path, url)
        prod = choose_prod_branch(ls_remote_heads(self.git, url), self.prod_branches, repo=repo)
        self.git.run(
            ["fetch", "-q", "--no-tags", "origin", f"+refs/heads/{prod}:refs/heads/{prod}"],
            cwd=path,
            network=True,
        )
        if self.git.run(["symbolic-ref", "HEAD"], cwd=path, check=False) != f"refs/heads/{prod}":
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

    def _refresh_if_stale(self, repo: str) -> None:
        """One refresh among concurrent callers; a stale mirror beats failing."""
        if not self._stale(repo):
            return
        try:
            with mirror_lock(self.mirror_path(repo), timeout=self.lock_wait_sec):
                if self._stale(repo):  # someone else may have refreshed while we waited
                    self._refresh_locked(repo)
        except Exception as exc:
            if not self.has(repo):
                raise
            log.warning(
                "mirror prepare using stale mirror repo=%s age_sec=%s err=%s",
                repo,
                self.age_sec(repo),
                exc,
            )

    def branch_exists(self, repo: str, branch: str) -> bool:
        """Whether the remote has `branch` (one ls-remote; lets a caller avoid a second clone)."""
        return check_branch_name(branch) in ls_remote_heads(self.git, remote_url(self.base_url, repo))

    def prepare(self, repo: str, *, dest: Path, branch: str | None = None) -> PreparedRepo:
        url = remote_url(self.base_url, repo)
        if branch:
            branch = check_branch_name(branch)
        self._refresh_if_stale(repo)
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
            else:
                clear_dir(dest)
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
