"""What a session may commit and push: without an approved design, only docs/."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable

from am_dev_agent.adapters.workflow.model import FINISHED, WorkItem
from am_dev_agent.shared.errors import BadRequestError

log = logging.getLogger(__name__)

DOCS = "docs"


def past_design(item: WorkItem) -> bool:
    """Approved, or nothing left to approve: a person skipped the plan, or the work is
    already past implement (stored before approval existed)."""
    plan = item.stages.get("plan")
    implement = item.stages.get("implement")
    return bool(
        item.plan_approved_by
        or (plan is not None and plan.status == "skipped")
        or (implement is not None and implement.status in FINISHED)
    )


def limited_to_docs(phase: str, repo: str | None, item: WorkItem | None) -> bool:
    """Decided once, when the session is created: a later phase change must not lift it."""
    name = (phase or "").strip().lower()
    if not repo:
        return False
    if name == "plan":
        return True
    return name in {"analysis", "review"} and not (item is not None and past_design(item))


REFUSED = "push refused: changes outside docs/ without an approved design"

# Runs `git <args>` in the session's worktree, raising on a non-zero exit.
GitRun = Callable[..., str]


def docs_push_sha(run: GitRun, branch: str, base_sha: str | None) -> str | None:
    """The one commit a docs-only session may push to `branch`, or None.

    Compared with what the server holds (else the recorded base), never with local
    tracking refs: the CLI can write those, and can move HEAD. Push the returned sha,
    so nothing committed after this check goes with it. Fails closed.
    """
    ref = f"refs/heads/{branch}"
    plain = ["--no-replace-objects", "-c", "core.quotepath=off"]
    try:
        # The CLI can edit the repo config: what is checked must be what receives the push.
        fetch = run(["remote", "get-url", "--all", "origin"]).split()
        if len(fetch) != 1 or run(["remote", "get-url", "--push", "--all", "origin"]).split() != fetch:
            log.warning("origin fetch and push destinations differ for %s", branch)
            return None
        sha = run(["rev-parse", "--verify", ref]).strip()
        remote = run(["ls-remote", "origin", ref], network=True).split()
        anchor = remote[0] if remote else (base_sha or "")
        if not sha or not anchor:
            return None
        run(["merge-base", "--is-ancestor", anchor, sha])
        # Final content, then every commit on the way (code added and reverted).
        names = run([*plain, "diff", "--name-only", "--no-renames", anchor, sha])
        names += "\n" + run(
            [*plain, "log", "-c", "--format=", "--name-only", "--no-renames", f"{anchor}..{sha}"]
        )
    except (BadRequestError, OSError, subprocess.SubprocessError) as exc:
        log.warning("docs-only check failed for %s: %s", branch, exc)
        return None
    if all(line.startswith(f"{DOCS}/") for line in names.splitlines() if line.strip()):
        return sha
    return None


def off_branch_note(run: GitRun, branch: str) -> str | None:
    """Says so when HEAD left the session branch: what was committed there stays behind."""
    try:
        head = run(["rev-parse", "HEAD"]).strip()
        tip = run(["rev-parse", f"refs/heads/{branch}"]).strip()
    except (BadRequestError, OSError, subprocess.SubprocessError):
        return None
    if head == tip:
        return None
    return f"HEAD is not on {branch}: commits made there were not pushed"


def local_git(worktree: str) -> GitRun:
    def run(args: list[str], *, network: bool = False) -> str:
        return subprocess.run(
            ["git", "-C", worktree, *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30, check=True,
        ).stdout

    return run
