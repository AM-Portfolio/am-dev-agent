"""Git worktree isolation — one worktree per piece of work (branch), reused not duplicated."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from am_dev_agent.adapters.git_worktree.naming import (
    branch_for,
    derive_slug,
    kind_for,
    worktree_dir_for,
)
from am_dev_agent.adapters.repo_source.gitcmd import check_repo_name
from am_dev_agent.shared.config import (
    default_base_branch,
    env,
    worktree_enabled,
    workspace_root,
)
from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("git_worktree")


@dataclass(slots=True)
class WorktreeInfo:
    repo: str
    repo_root: str
    worktree_path: str
    branch: str
    base_sha: str
    slug: str = ""
    reused: bool = False


def _run(args: list[str], *, cwd: Path | None = None) -> str:
    # Disable repo hooks (am-scripts post-checkout etc.) inside agent worktrees.
    cmd = ["git", "-c", "core.hooksPath="] + args[1:] if args[:1] == ["git"] else args
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        log.error(
            "git command failed cwd=%s cmd=%s err=%s",
            cwd,
            " ".join(cmd[:6]),
            err[:300],
        )
        raise BadRequestError(f"git failed ({' '.join(cmd)}): {err}")
    return (proc.stdout or "").strip()


class GitWorktreeManager:
    """Creates/removes session worktrees under DEV_AGENT_WORKSPACE_ROOT/<repo>/wt-*."""

    def __init__(
        self,
        *,
        root: Path | None = None,
        enabled: bool | None = None,
        base_branch: str | None = None,
    ) -> None:
        self.root = root or workspace_root()
        self.enabled = worktree_enabled() if enabled is None else enabled
        self.base_branch = base_branch or default_base_branch()

    def resolve_repo_root(self, repo: str) -> Path:
        name = (repo or "").strip()
        if not name:
            raise BadRequestError("repo required for worktree")
        # Never accept path escapes — repo is a single path segment.
        if "/" in name or "\\" in name or name in {".", ".."}:
            raise BadRequestError("repo must be a single catalog name (no path)")
        candidate = (self.root / name).resolve()
        if not str(candidate).startswith(str(self.root.resolve())):
            raise BadRequestError("repo path escapes workspace root")
        if not candidate.is_dir():
            raise BadRequestError(
                f"repo clone not found at {candidate} "
                f"(set DEV_AGENT_WORKSPACE_ROOT and clone {name} there)"
            )
        git_dir = candidate / ".git"
        if not git_dir.exists():
            raise BadRequestError(f"not a git repo: {candidate}")
        return candidate

    def create(
        self,
        *,
        repo: str,
        session_id: str,
        task: str,
        slug: str | None = None,
        repo_root: Path | str | None = None,
        base_branch: str | None = None,
        branch: str | None = None,
        base_commit: str | None = None,
    ) -> WorktreeInfo:
        """Create or reuse the worktree for this work (feature/<slug> or fix/<slug>).

        Order: (1) a worktree already holds the branch -> reuse it; (2) branch exists
        without a worktree -> attach one without -b; (3) create branch + worktree.

        `repo_root`/`base_branch` take a checkout prepared by a repo source
        (PreparedRepo.repo_root / .base_branch) instead of the local clone under root.
        """
        # repo becomes a path segment of the worktree dir: validate it on every path
        # (resolve_repo_root is skipped when a prepared repo_root is passed).
        repo = check_repo_name(repo)
        kind = branch.split("/", 1)[0] if branch and "/" in branch else kind_for(task)
        work_slug = derive_slug(task, slug, kind=kind)
        branch = branch or branch_for(kind, work_slug)
        dirname = worktree_dir_for(work_slug, repo=repo)
        wt_dir_env = env("DEV_AGENT_WORKTREE_DIR")
        wt_base = Path(wt_dir_env) if wt_dir_env else (self.root / ".worktrees")

        if not self.enabled:
            fake = wt_base / dirname
            reused = fake.exists()
            fake.mkdir(parents=True, exist_ok=True)
            repo_root = str(self.root / repo)
            log.info(
                "worktree %s session_id=%s repo=%s repo_root=%s "
                "worktree_path=%s branch=%s base=dry-run base_sha=dry-run enabled=False",
                "reuse" if reused else "create",
                session_id,
                repo,
                repo_root,
                fake,
                branch,
            )
            return WorktreeInfo(
                repo=repo,
                repo_root=repo_root,
                worktree_path=str(fake),
                branch=branch,
                base_sha="dry-run",
                slug=work_slug,
                reused=reused,
            )

        if repo_root is not None:
            repo_root = Path(repo_root).resolve()
            if not (repo_root / ".git").exists():
                raise BadRequestError(f"not a git repo: {repo_root}")
        else:
            repo_root = self.resolve_repo_root(repo)
        wt_path = wt_base / dirname
        base = (
            self._pinned(repo_root, base_commit)
            if base_commit
            else self._resolve_base(repo_root, wanted=base_branch)
        )
        _run(["git", "worktree", "prune"], cwd=repo_root)

        held_at = self._worktree_holding(repo_root, branch)
        if base_commit and (held_at is not None or self._branch_exists(repo_root, branch)):
            raise BadRequestError(
                f"branch {branch} already exists; a pinned session needs its own slug"
            )
        if held_at is not None:
            if held_at.resolve() == repo_root.resolve():
                raise BadRequestError(
                    f"branch {branch} is checked out in the main clone {repo_root}; "
                    "refusing to hand out the main clone as a worktree"
                )
            base_sha = _run(["git", "merge-base", base, branch], cwd=repo_root)
            self._warn_if_behind(repo_root, base, branch)
            log.info(
                "worktree reuse session_id=%s repo=%s repo_root=%s "
                "worktree_path=%s branch=%s base=%s base_sha=%s enabled=True",
                session_id,
                repo,
                repo_root,
                held_at,
                branch,
                base,
                base_sha,
            )
            return WorktreeInfo(
                repo=repo,
                repo_root=str(repo_root),
                worktree_path=str(held_at.resolve()),
                branch=branch,
                base_sha=base_sha,
                slug=work_slug,
                reused=True,
            )

        if wt_path.exists():
            raise BadRequestError(
                f"{wt_path} exists but is not a registered worktree of {repo_root}; "
                "remove it or pick a different slug"
            )
        wt_path.parent.mkdir(parents=True, exist_ok=True)

        branch_exists = self._branch_exists(repo_root, branch)
        if branch_exists:
            base_sha = _run(["git", "merge-base", base, branch], cwd=repo_root)
            self._warn_if_behind(repo_root, base, branch)
            add_args = ["git", "worktree", "add", str(wt_path), branch]
        else:
            base_sha = _run(["git", "rev-parse", base], cwd=repo_root)
            add_args = ["git", "worktree", "add", "-b", branch, str(wt_path), base]
        log.info(
            "worktree create session_id=%s repo=%s repo_root=%s "
            "worktree_path=%s branch=%s base=%s base_sha=%s existing_branch=%s enabled=True",
            session_id,
            repo,
            repo_root,
            wt_path.resolve(),
            branch,
            base,
            base_sha,
            branch_exists,
        )
        _run(add_args, cwd=repo_root)
        info = WorktreeInfo(
            repo=repo,
            repo_root=str(repo_root),
            worktree_path=str(wt_path.resolve()),
            branch=branch,
            base_sha=base_sha,
            slug=work_slug,
            reused=False,
        )
        log.info(
            "worktree create done session_id=%s worktree_path=%s branch=%s",
            session_id,
            info.worktree_path,
            info.branch,
        )
        return info

    def _pinned(self, repo_root: Path, commit: str) -> str:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise BadRequestError(f"commit {commit} is not in {repo_root}")
        return proc.stdout.strip()

    def _branch_exists(self, repo_root: Path, branch: str) -> bool:
        proc = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0

    def _worktree_holding(self, repo_root: Path, branch: str) -> Path | None:
        """Path of the worktree that has `branch` checked out, if any."""
        out = _run(["git", "worktree", "list", "--porcelain"], cwd=repo_root)
        current: str | None = None
        for line in out.splitlines():
            if line.startswith("worktree "):
                current = line[len("worktree ") :].strip()
            elif line.startswith("branch ") and current:
                if line[len("branch ") :].strip() == f"refs/heads/{branch}":
                    return Path(current)
        return None

    def _warn_if_behind(self, repo_root: Path, base: str, branch: str) -> None:
        proc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", base, branch],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            log.warning(
                "worktree branch behind base repo_root=%s branch=%s base=%s "
                "(rebase_session is the explicit action; not rebasing here)",
                repo_root,
                branch,
                base,
            )

    def _resolve_base(self, repo_root: Path, wanted: str | None = None) -> str:
        wanted = wanted or self.base_branch
        # Prefer local branch, then origin/, then HEAD.
        for ref in (wanted, f"origin/{wanted}", "main", "origin/main", "HEAD"):
            proc = subprocess.run(
                ["git", "rev-parse", "--verify", ref],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                return ref
        raise BadRequestError(f"no base branch found in {repo_root}")

    def remove(self, *, repo_root: str, worktree_path: str) -> None:
        log.info(
            "worktree remove start repo_root=%s worktree_path=%s enabled=%s",
            repo_root,
            worktree_path,
            self.enabled,
        )
        if not self.enabled:
            p = Path(worktree_path)
            if p.exists():
                # best-effort cleanup of dry dirs
                try:
                    for child in p.rglob("*"):
                        if child.is_file():
                            child.unlink(missing_ok=True)
                    for child in sorted(p.rglob("*"), reverse=True):
                        if child.is_dir():
                            child.rmdir()
                    p.rmdir()
                    log.info("worktree remove done (dry) path=%s", worktree_path)
                except OSError as exc:
                    log.warning(
                        "worktree remove failed (dry) path=%s err=%s",
                        worktree_path,
                        exc,
                    )
            return
        root = Path(repo_root)
        wt = Path(worktree_path)
        if not wt.exists():
            log.info("worktree remove skip missing path=%s", worktree_path)
            return
        try:
            _run(["git", "worktree", "remove", "--force", str(wt)], cwd=root)
            log.info(
                "worktree remove done repo_root=%s worktree_path=%s",
                repo_root,
                worktree_path,
            )
        except BadRequestError:
            log.exception(
                "worktree remove failed repo_root=%s worktree_path=%s",
                repo_root,
                worktree_path,
            )
            raise

    def is_branch_merged_into_base(
        self, *, repo_root: str, branch: str, base: str | None = None
    ) -> bool:
        """True when branch tip is an ancestor of the integration base (reachable)."""
        if not self.enabled:
            log.info(
                "worktree merge-check skipped enabled=False branch=%s",
                branch,
            )
            return False
        root = Path(repo_root)
        if not root.is_dir() or not branch:
            return False
        base_ref = base or self._resolve_base(root)
        tip = _run(["git", "rev-parse", branch], cwd=root)
        # branch tip ancestor of base ⇒ merged (or fast-forwarded) into base
        proc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", tip, base_ref],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
        merged = proc.returncode == 0
        log.info(
            "worktree merge-check repo_root=%s branch=%s base=%s tip=%s merged=%s",
            repo_root,
            branch,
            base_ref,
            tip[:12],
            merged,
        )
        return merged

    def rebase_onto_base(self, *, worktree_path: str, repo_root: str) -> str:
        """Rebase session branch onto current base; return new base sha."""
        if not self.enabled:
            log.info(
                "worktree rebase dry-run worktree_path=%s",
                worktree_path,
            )
            return "dry-run-rebased"
        root = Path(repo_root)
        wt = Path(worktree_path)
        base = self._resolve_base(root)
        before = _run(["git", "rev-parse", "HEAD"], cwd=wt)
        log.info(
            "worktree rebase start repo_root=%s worktree_path=%s base=%s before_sha=%s",
            repo_root,
            worktree_path,
            base,
            before[:12],
        )
        _run(["git", "fetch", "--all", "--prune"], cwd=root)
        _run(["git", "rebase", base], cwd=wt)
        after = _run(["git", "rev-parse", base], cwd=root)
        log.info(
            "worktree rebase done worktree_path=%s base=%s base_sha=%s",
            worktree_path,
            base,
            after[:12],
        )
        return after
