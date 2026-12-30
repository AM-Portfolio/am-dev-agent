"""A session can be pinned to a commit, so an eval case starts from the same code every time."""

from __future__ import annotations

from pathlib import Path

import pytest

from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict
from am_dev_agent.features.sessions.models import StartCodingSessionBody
from am_dev_agent.shared.errors import BadRequestError
from tests.adapters.test_worktree_naming_reuse import _git, clone  # noqa: F401 - fixture


def _commit(repo: Path, name: str) -> str:
    (repo / name).write_text("x\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def pinned(tmp_path, clone):  # noqa: F811
    old = _git(clone, "rev-parse", "HEAD")
    _commit(clone, "later.py")
    return GitWorktreeManager(root=tmp_path, enabled=True, base_branch="develop"), clone, old


def test_the_worktree_starts_from_the_given_commit(pinned):
    mgr, _, old = pinned
    info = mgr.create(repo="demo", session_id="code-a", task="add x", base_commit=old)
    assert info.base_sha == old and not (Path(info.worktree_path) / "later.py").exists()


def test_an_unknown_commit_is_refused(pinned):
    mgr, _, _ = pinned
    with pytest.raises(BadRequestError, match="commit"):
        mgr.create(repo="demo", session_id="code-a", task="add x", base_commit="0" * 40)


def test_an_existing_branch_is_not_silently_used_for_a_pinned_session(pinned):
    mgr, _, old = pinned
    mgr.create(repo="demo", session_id="code-a", task="add x")
    with pytest.raises(BadRequestError, match="already exists"):
        mgr.create(repo="demo", session_id="code-b", task="add x", base_commit=old)


@pytest.mark.parametrize("bad", ["main", "abc123", "--upload-pack=x", "g" * 40])
def test_only_a_full_commit_id_is_accepted(bad):
    with pytest.raises(ValueError):
        StartCodingSessionBody(backend="claude-code", task="t", baseSha=bad)


def test_the_commit_is_kept_with_the_session():
    from am_dev_agent.adapters.coding.remote_session import new_remote_session

    session = new_remote_session(session_id="code-t", backend="claude-code", requester="u",
                                 task="t", repo="am-x", slug="x")
    session.start_commit = "a" * 40
    assert session_from_dict(session_to_dict(session)).start_commit == "a" * 40


def test_a_no_push_session_never_pushes():
    from types import SimpleNamespace

    from am_dev_agent.worker.workspace import WorkspaceSaver

    session = SimpleNamespace(no_push=True, worktree_path="/nowhere", branch="feature/x")
    assert WorkspaceSaver.push(None, session) is True
    assert StartCodingSessionBody(backend="claude-code", task="t", noPush=True).noPush is True
