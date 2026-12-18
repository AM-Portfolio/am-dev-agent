"""Tests for deterministic evidence collection from a git worktree."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from am_dev_agent.adapters.workflow.evidence import collect_evidence


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("init\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    base_sha = _git(repo, "rev-parse", "HEAD")
    return repo, base_sha


def test_collect_evidence_counts_commits_and_open_todos(tmp_path: Path) -> None:
    repo, base_sha = _init_repo(tmp_path)
    (repo / "a.py").write_text("print(1)\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-m", "add a")

    todo_dir = repo / "docs" / "my-feat"
    todo_dir.mkdir(parents=True)
    (todo_dir / "TODO.md").write_text(
        "- [x] done item\n- [ ] open item\n", encoding="utf-8"
    )
    _git(repo, "add", "docs")
    _git(repo, "commit", "-m", "add todo")

    ev = collect_evidence(repo, base_sha=base_sha, slug="my-feat")
    assert ev.commits_ahead == 2
    assert "a.py" in ev.changed_files
    assert ev.todo_open == ("open item",)
    assert ev.check_configured is False
    assert ev.check_exit is None


def test_collect_evidence_records_check_exit_code(tmp_path: Path) -> None:
    repo, base_sha = _init_repo(tmp_path)
    ev_ok = collect_evidence(
        repo,
        base_sha=base_sha,
        slug="s",
        check_command=f'"{sys.executable}" -c "import sys; sys.exit(0)"',
    )
    assert ev_ok.check_configured is True
    assert ev_ok.check_exit == 0

    ev_fail = collect_evidence(
        repo,
        base_sha=base_sha,
        slug="s",
        check_command=f'"{sys.executable}" -c "import sys; sys.exit(3)"',
    )
    assert ev_fail.check_configured is True
    assert ev_fail.check_exit == 3


def test_check_command_timeout_counts_as_failed(tmp_path: Path) -> None:
    repo, base_sha = _init_repo(tmp_path)
    ev = collect_evidence(
        repo,
        base_sha=base_sha,
        slug="s",
        check_command=f'"{sys.executable}" -c "import time; time.sleep(5)"',
        check_timeout_sec=0.1,
    )
    assert ev.check_configured is True
    assert ev.check_exit is None
