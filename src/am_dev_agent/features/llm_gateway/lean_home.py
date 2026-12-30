"""A small HOME for the CLI child processes: the logins only, no skills, rules or MCP config.

The shared CLI-home volume also holds everything `am ai sync` installs (skills, rules, the hub MCP
config). A headless CLI loads all of that on every start, which is much of the wait for a one-line
question. The gateway copies just the login files into its own folder and runs the CLIs there.
Files the CLI refreshes (a new token) are copied back, but only over files that already exist on the
volume, so the login folders keep their file names.
"""

from __future__ import annotations

import shutil
import threading
from pathlib import Path

from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("llm_gateway")

# Where each CLI keeps its sign-in, relative to HOME. A folder is copied whole, minus the skips below.
LOGIN_ROOTS: dict[str, tuple[str, ...]] = {
    "cursor": (".config/cursor", ".cursor/cli-config.json"),
    "antigravity": (".gemini",),
    "claude": (".claude.json", ".claude/.credentials.json"),
}
SKIP_DIRS = frozenset({
    "skills", "rules", "commands", "agents", "hooks", "plugins", "workflows", "global_workflows",
    "log", "logs", "cache", "crashes", "media_cas", "conversations", "implicit", "projects",
    "brain", "knowledge", "scratch", "node_modules",
})
SKIP_FILES = frozenset({"mcp.json", "mcp_config.json", "GEMINI.md", "CLAUDE.md"})
SKIP_SUFFIXES = (".db", ".log", ".pb", ".sqlite")
MAX_BYTES = 2_000_000


def _wanted(rel: Path) -> bool:
    return (
        not any(part in SKIP_DIRS for part in rel.parts[:-1])
        and rel.name not in SKIP_FILES
        and not rel.name.endswith(SKIP_SUFFIXES)
    )


def _files(base: Path, root: str) -> list[Path]:
    """Paths (relative to `base`) of the files under one login root that may be copied."""
    top = base / root
    found = [top] if top.is_file() else list(top.rglob("*")) if top.is_dir() else []
    out: list[Path] = []
    for p in found:
        try:
            rel = p.relative_to(base)
            if p.is_file() and not p.is_symlink() and p.stat().st_size <= MAX_BYTES and _wanted(rel):
                out.append(rel)
        except OSError:
            continue
    return out


class LeanHome:
    def __init__(self, source: Path, home: Path) -> None:
        self.source, self.home = source, home
        self._lock = threading.Lock()

    def sync_in(self, backend: str) -> int:
        """Copy the backend's login files that are missing or older here. Returns how many were copied."""
        copied = 0
        with self._lock:
            for root in LOGIN_ROOTS.get(backend, ()):
                for rel in _files(self.source, root):
                    src, dst = self.source / rel, self.home / rel
                    try:
                        if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
                            continue
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, dst)
                        copied += 1
                    except OSError as exc:
                        log.warning("lean home: cannot copy %s: %s", rel, exc.strerror or exc)
        return copied

    def sync_back(self, backend: str) -> int:
        """Write files the CLI changed (a refreshed token) over their copy on the volume. Never adds files."""
        written = 0
        with self._lock:
            for root in LOGIN_ROOTS.get(backend, ()):
                for rel in _files(self.home, root):
                    src, dst = self.home / rel, self.source / rel
                    try:
                        if dst.is_file() and src.stat().st_mtime > dst.stat().st_mtime + 1:
                            shutil.copy2(src, dst)
                            written += 1
                    except OSError as exc:
                        log.warning("lean home: cannot save %s: %s", rel, exc.strerror or exc)
        return written
