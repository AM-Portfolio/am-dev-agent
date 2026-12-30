"""Track files / symbols / contracts from a session worktree diff."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("change_tracker")

_GIT_TIMEOUT_SEC = 60


@dataclass(slots=True)
class ChangeSet:
    files: list[str] = field(default_factory=list)
    symbols: list[str] = field(default_factory=list)
    contracts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "files": list(self.files),
            "symbols": list(self.symbols),
            "contracts": list(self.contracts),
        }


_SYMBOL_RE = re.compile(
    r"^\+\s*(?:(?:public|private|protected|static|async|export|def|class|function|fn|interface|type)\s+)+([A-Za-z_][\w]*)",
    re.MULTILINE,
)
_SYMBOL_RE_SIMPLE = re.compile(
    r"^\+\s*(?:def|class|function|interface|type|export\s+(?:async\s+)?function|export\s+class|export\s+interface|export\s+type)\s+([A-Za-z_][\w]*)",
    re.MULTILINE,
)
_JAVA_RE = re.compile(
    r"^\+\s*(?:public|private|protected)?\s*(?:static\s+)?(?:[\w.<>,\[\]]+\s+)+([A-Za-z_][\w]*)\s*\(",
    re.MULTILINE,
)

_CONTRACT_HINTS = (
    "openapi",
    "/api/",
    "routes.py",
    "router.py",
    "controller",
    ".proto",
    "schema",
)


class ChangeTracker:
    def scan(
        self,
        *,
        worktree_path: str | None,
        base_sha: str | None = None,
        files_override: list[str] | None = None,
        diff_text: str | None = None,
    ) -> ChangeSet:
        if files_override is not None:
            files = sorted(set(files_override))
            symbols = self._symbols_from_diff(diff_text or "")
            contracts = [f for f in files if self._is_contract(f)]
            return ChangeSet(files=files, symbols=symbols, contracts=contracts)

        if not worktree_path:
            return ChangeSet()
        wt = Path(worktree_path)
        if not (wt / ".git").exists() and not self._is_worktree(wt):
            # dry synthetic worktree — no git
            return ChangeSet()

        files = self._diff_names(wt, base_sha)
        diff = self._diff_text(wt, base_sha)
        symbols = self._symbols_from_diff(diff)
        contracts = [f for f in files if self._is_contract(f)]
        log.info(
            "scan worktree_path=%s base_sha=%s files=%s symbols=%s contracts=%s",
            worktree_path,
            (base_sha or "-")[:12],
            len(files),
            len(symbols),
            len(contracts),
        )
        return ChangeSet(files=files, symbols=symbols, contracts=contracts)

    def _is_worktree(self, wt: Path) -> bool:
        git = wt / ".git"
        if git.is_file():
            return True
        return git.is_dir()

    def _diff_names(self, wt: Path, base_sha: str | None) -> list[str]:
        args = ["git", "diff", "--name-only"]
        if base_sha and base_sha not in {"dry-run", "dry-run-rebased"}:
            args.append(base_sha)
        try:
            proc = subprocess.run(
                args, cwd=str(wt), capture_output=True, text=True, check=False,
                timeout=_GIT_TIMEOUT_SEC,
            )
        except subprocess.TimeoutExpired:
            log.warning("git diff timed out worktree=%s", wt)
            return []
        if proc.returncode != 0:
            return []
        return sorted({ln.strip() for ln in proc.stdout.splitlines() if ln.strip()})

    def _diff_text(self, wt: Path, base_sha: str | None) -> str:
        args = ["git", "diff", "-U0"]
        if base_sha and base_sha not in {"dry-run", "dry-run-rebased"}:
            args.append(base_sha)
        try:
            proc = subprocess.run(
                args, cwd=str(wt), capture_output=True, text=True, check=False,
                timeout=_GIT_TIMEOUT_SEC,
            )
        except subprocess.TimeoutExpired:
            log.warning("git diff timed out worktree=%s", wt)
            return ""
        return proc.stdout or ""

    def _symbols_from_diff(self, diff: str) -> list[str]:
        found: set[str] = set()
        for rx in (_SYMBOL_RE_SIMPLE, _SYMBOL_RE, _JAVA_RE):
            for m in rx.finditer(diff):
                found.add(m.group(1))
        return sorted(found)

    def _is_contract(self, path: str) -> bool:
        low = path.lower().replace("\\", "/")
        return any(h in low for h in _CONTRACT_HINTS)
