"""Vendor-neutral checkpoint so a stopped session can resume on any coding CLI.

Source of truth is git (the worktree and a WIP commit), `docs/<slug>/TODO.md`, and the
event ledger. The checkpoint (resume.json, or a row in dev_agent.checkpoints) only adds
what git cannot hold: the vendor session id, the last event index and why it stopped.
"""

from __future__ import annotations

import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from am_dev_agent.adapters.checkpoint_store.factory import build_checkpoint_store
from am_dev_agent.adapters.checkpoint_store.port import CheckpointStorePort
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.runtime import event_count, session_events_path
from am_dev_agent.adapters.coding.write_scope import DOCS
from am_dev_agent.adapters.session_policy.prompt_files import load_prompt
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("coding.checkpoint")

_TODO_RE = re.compile(r"^\s*[-*]\s+\[(?P<mark>[ xX])\]\s+(?P<text>.+?)\s*$")
_GIT_ID = ["-c", "user.name=am-dev-agent", "-c", "user.email=am-dev-agent@localhost"]


_store: CheckpointStorePort | None = None
_store_lock = threading.Lock()


def configure_checkpoint_store(store: CheckpointStorePort | None) -> None:
    """Install the checkpoint store (tests, worker); None resets to the lazy default."""
    global _store
    with _store_lock:
        _store = store


def _checkpoint_store() -> CheckpointStorePort:
    global _store
    with _store_lock:
        if _store is None:
            _store = build_checkpoint_store()
        return _store


def parse_todo(worktree: str | None, slug: str | None) -> tuple[list[str], list[str]]:
    """Return (done, open) items from docs/<slug>/TODO.md; empty when there is none."""
    if not worktree or not slug:
        return [], []
    path = Path(worktree) / "docs" / slug / "TODO.md"
    if not path.is_file():
        return [], []
    done: list[str] = []
    todo: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _TODO_RE.match(line)
        if m:
            (done if m.group("mark").lower() == "x" else todo).append(m.group("text"))
    return done, todo


def _git(worktree: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *_GIT_ID, *args],
        cwd=worktree,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def wip_commit(worktree: str | None, message: str, *, docs_only: bool = False) -> str | None:
    """Commit everything (or only docs/) locally, never pushed. Returns the sha or None."""
    if not worktree or not Path(worktree).is_dir():
        return None
    try:
        only = ("--", DOCS) if docs_only else ()
        if not _git(worktree, "status", "--porcelain", *only).stdout.strip():
            return None
        _git(worktree, "add", "-A", *only)
        done = _git(worktree, "commit", "-m", message, *only)
        if done.returncode != 0:
            log.warning("wip commit failed worktree=%s err=%s", worktree, done.stderr[-200:])
            return None
        return _git(worktree, "rev-parse", "HEAD").stdout.strip() or None
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("wip commit error worktree=%s: %s", worktree, exc)
        return None


def diff_stat(worktree: str | None, base_sha: str | None) -> str:
    if not worktree or not base_sha or not Path(worktree).is_dir():
        return ""
    try:
        return _git(worktree, "diff", "--stat", f"{base_sha}..HEAD").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def write_checkpoint(
    session: CodingSession, *, reason: str, detail: str | None, wip_sha: str | None
) -> dict[str, Any]:
    done, todo = parse_todo(session.worktree_path, session.slug)
    data = {
        "sessionId": session.id,
        "reason": reason,
        "detail": detail,
        "backend": session.backend,
        "vendorSessionId": session.vendor_session_id,
        "phase": session.session_policy.phase,
        "slug": session.slug,
        "branch": session.branch,
        "lastEventIndex": event_count(session.id),
        "wipCommit": wip_sha,
        "todoDone": done,
        "todoOpen": todo,
        "at": time.time(),
    }
    _checkpoint_store().write(session.id, data)
    return data


def read_checkpoint(session_id: str) -> dict[str, Any] | None:
    return _checkpoint_store().read(session_id)


def restamp_checkpoint(session: CodingSession, *, reason: str, detail: str | None) -> dict[str, Any]:
    """Set why the run stopped on the last checkpoint, keeping its WIP commit and TODO.

    For a stop recorded by someone other than the worker (the reaper): the worker's last
    checkpoint says "autosave", which the handoff would report as the stop reason.
    Without a checkpoint a fresh one is written (no WIP commit).
    """
    cp = read_checkpoint(session.id)
    if cp is None:
        return write_checkpoint(session, reason=reason, detail=detail, wip_sha=None)
    data = {**cp, "reason": reason, "detail": detail, "at": time.time()}
    _checkpoint_store().write(session.id, data)
    return data


def build_handoff(session: CodingSession, cp: dict[str, Any] | None) -> str:
    """Brief that tells the next agent where the previous one stopped."""
    cp = cp or {}
    done = cp.get("todoDone") or []
    todo = cp.get("todoOpen") or []
    lines = [
        load_prompt("resume_handoff_header"),
        f"The previous run ({cp.get('backend') or 'unknown'}) stopped: "
        f"{cp.get('reason') or 'unknown'}"
        + (f" ({cp.get('detail')})" if cp.get("detail") else "")
        + ".",
        f"Branch `{session.branch}` in this worktree holds all its work"
        + (f"; last checkpoint commit {cp['wipCommit'][:10]}." if cp.get("wipCommit") else "."),
    ]
    stat = diff_stat(session.worktree_path, session.base_sha)
    if stat:
        lines += ["", "Changes so far (git diff --stat):", stat]
    if done:
        lines += ["", "Already done, do NOT redo:"] + [f"- {t}" for t in done]
    if todo:
        lines += ["", "Still open, continue with the first one:"] + [f"- {t}" for t in todo]
    else:
        lines += [
            "",
            "No TODO list found: read the worktree and `git log`, then finish the task.",
        ]
    tail = [ln for ln in session.logs[-40:] if ln.strip()][-8:]
    if tail:
        lines += ["", "Last output of the previous run:"] + [f"> {ln[:200]}" for ln in tail]
    answered = [d for d in session.decisions if d.get("how") == "human"]
    if answered:
        lines += ["", "Questions already answered by the user, follow these:"]
        lines += [f"- {d.get('question')} -> {d.get('pick')}" for d in answered]
    lines += ["", "Original task:", session.task]
    return "\n".join(lines)
