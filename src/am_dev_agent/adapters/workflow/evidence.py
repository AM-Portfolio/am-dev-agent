"""Collect deterministic Evidence from a session's worktree."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

from am_dev_agent.adapters.workflow.model import Evidence
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("workflow.evidence")

_OPEN_TODO_RE = re.compile(r"^\s*[-*]\s*\[\s\]\s*(.+?)\s*$")


def _git_lines(worktree: Path, *args: str) -> tuple[int, list[str]]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(worktree), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("git %s failed in %s: %s", args[0] if args else "", worktree, exc)
        return 1, []
    if proc.returncode != 0:
        return proc.returncode, []
    return 0, [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def count_commits_ahead(worktree: Path, base_sha: str) -> int:
    if not (base_sha or "").strip():
        return 0
    rc, lines = _git_lines(worktree, "rev-list", "--count", f"{base_sha}..HEAD")
    if rc != 0 or not lines:
        return 0
    try:
        return int(lines[0])
    except ValueError:
        return 0


def list_changed_files(worktree: Path, base_sha: str) -> tuple[str, ...]:
    if not (base_sha or "").strip():
        return ()
    # Unquoted, or a non-ASCII docs path does not start with "docs/".
    rc, lines = _git_lines(
        worktree, "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", f"{base_sha}..HEAD"
    )
    return tuple(lines) if rc == 0 else ()


def parse_open_todos(worktree: Path, slug: str) -> tuple[str, ...]:
    if not (slug or "").strip():
        return ()
    todo_path = worktree / "docs" / slug / "TODO.md"
    if not todo_path.is_file():
        return ()
    open_items: list[str] = []
    for line in todo_path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _OPEN_TODO_RE.match(line)
        if m:
            open_items.append(m.group(1))
    return tuple(open_items)


_TODO_ITEM_RE = re.compile(r"^\s*[-*]\s*\[([ xX])\]\s*(.+?)\s*$")


def parse_todos(worktree: Path, slug: str) -> tuple[tuple[str, bool], ...]:
    """(text, done) for each task in docs/<slug>/TODO.md."""
    text = _pack_text(worktree, slug, "TODO.md", 65536)
    # Capped: the agent writes this file and the list goes into an event.
    items: list[tuple[str, bool]] = []
    size = 0
    for line in text.splitlines():
        if not (m := _TODO_ITEM_RE.match(line)):
            continue
        task = m.group(2)[:300]
        size += len(task.encode("utf-8")) + 32
        if len(items) == 200 or size > 48_000:  # an event holds 64 KiB
            break
        items.append((task, m.group(1) != " "))
    return tuple(items)


def read_design(worktree: Path, slug: str, *, limit: int = 65536) -> str:
    """Text of docs/<slug>/PLAN.md, or ""."""
    return _pack_text(worktree, slug, "PLAN.md", limit)


def _pack_text(worktree: Path, slug: str, name: str, limit: int) -> str:
    """The agent controls the worktree, and this text is served by the API, so a path
    that leads outside it is refused."""
    if not (slug or "").strip():
        return ""
    try:
        root = worktree.resolve()
        docs = (root / "docs").resolve()
        if not docs.is_relative_to(root):
            return ""
        path = (docs / slug / name).resolve()
        if not path.is_relative_to(docs) or not path.is_file():
            return ""
        with path.open(encoding="utf-8", errors="replace") as handle:
            return handle.read(limit)
    except (OSError, RuntimeError) as exc:  # RuntimeError: a symlink loop, before 3.13
        log.warning("cannot read %s for %s: %s", name, slug, exc)
        return ""


def run_check_command(
    worktree: Path, command: str | None, *, timeout_sec: float = 300.0
) -> tuple[bool, int | None]:
    cmd = (command or "").strip()
    if not cmd:
        return False, None
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=str(worktree),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        return True, proc.returncode
    except subprocess.TimeoutExpired:
        log.warning("check command timed out after %ss in %s", timeout_sec, worktree)
        return True, None
    except OSError as exc:
        log.warning("check command failed to start in %s: %s", worktree, exc)
        return True, 1


def collect_evidence(
    worktree: Path,
    *,
    base_sha: str,
    slug: str,
    check_command: str | None = None,
    check_timeout_sec: float = 300.0,
    plan_result: dict[str, Any] | None = None,
    review_result: dict[str, Any] | None = None,
    pr_url: str | None = None,
) -> Evidence:
    """Gather git, TODO, check-command, and result-envelope facts from `worktree`."""
    configured, check_exit = run_check_command(
        worktree, check_command, timeout_sec=check_timeout_sec
    )
    return Evidence(
        commits_ahead=count_commits_ahead(worktree, base_sha),
        changed_files=list_changed_files(worktree, base_sha),
        todo_open=parse_open_todos(worktree, slug),
        plan_result=plan_result,
        review_result=review_result,
        check_exit=check_exit,
        check_configured=configured,
        pr_url=pr_url,
    )
