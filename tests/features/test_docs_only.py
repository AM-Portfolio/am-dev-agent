"""A session without an approved design may commit and push only files under docs/."""

from __future__ import annotations

import subprocess

import pytest

from am_dev_agent.adapters.coding import runtime
from am_dev_agent.adapters.coding.checkpoint import wip_commit
from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.repo_source.gitcmd import GitRunner
from am_dev_agent.adapters.session_policy.policy import default_session_policy
from am_dev_agent.adapters.session_store.codec import session_from_dict, session_to_dict
from am_dev_agent.worker.workspace import WorkspaceSaver
from tests.features.test_design_first import _item, _start
from tests.features.test_plan_approval_api import world  # noqa: F401
from tests.features.test_workflow_wiring import _registry


@pytest.fixture
def coding(monkeypatch):
    return _registry(monkeypatch)


def _git(cwd, *args) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A clone on feature/x with a bare origin."""
    origin, wt = tmp_path / "origin.git", tmp_path / "wt"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(wt)], check=True, capture_output=True)
    hooks = tmp_path / "nohooks"  # this machine has global hooks
    hooks.mkdir()
    _git(wt, "config", "core.hooksPath", str(hooks))
    (wt / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(wt, "add", "-A")
    _git(wt, "commit", "-qm", "base")
    _git(wt, "push", "-q", "origin", "HEAD:refs/heads/main")
    _git(wt, "checkout", "-q", "-b", "feature/x")
    return wt, origin


def _edit(wt) -> None:
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    (wt / "docs" / "x").mkdir(parents=True, exist_ok=True)
    (wt / "docs" / "x" / "PLAN.md").write_text("plan\n", encoding="utf-8")


def _session(wt, *, docs_only: bool):
    s = new_remote_session(
        session_id="code-1", backend="claude_code", task="t", requester="u", repo="am-x", slug="x"
    )
    s.worktree_path, s.branch, s.docs_only = str(wt), "feature/x", docs_only
    s.base_sha = _git(wt, "rev-parse", "origin/main")
    return s


def _saver():
    return WorkspaceSaver(git=GitRunner(), tracker=None, wip_commit=wip_commit, push_timeout=30)


def _pushed(origin) -> str:
    return _git(origin, "log", "--format=", "--name-only", "feature/x", "--not", "main")


@pytest.mark.parametrize("docs_only, pushed", [(True, ["docs/x/PLAN.md"]),
                                               (False, ["app.py", "docs/x/PLAN.md"])])
def test_autosave_pushes_only_what_the_session_may_write(repo, docs_only, pushed):
    wt, origin = repo
    _edit(wt)
    _saver().autosave(_session(wt, docs_only=docs_only))
    assert sorted(_pushed(origin).split()) == pushed


def test_code_the_cli_committed_itself_is_never_pushed(repo):
    wt, origin = repo
    _edit(wt)
    _git(wt, "add", "-A")
    _git(wt, "commit", "-qm", "sneaky")
    assert _saver().push(_session(wt, docs_only=True)) is False
    assert _git(origin, "branch", "--list", "feature/x") == ""


def test_code_staged_by_the_cli_is_not_swept_into_the_docs_commit(repo):
    wt, origin = repo
    _edit(wt)
    _git(wt, "add", "app.py")
    _saver().autosave(_session(wt, docs_only=True))
    assert _pushed(origin).split() == ["docs/x/PLAN.md"]


def test_pause_commits_only_docs(repo):
    wt, _ = repo
    _edit(wt)
    runtime.pause_session(_session(wt, docs_only=True), reason="operator")
    assert _git(wt, "status", "--porcelain", "--", "app.py").endswith("app.py")


def test_local_exit_pushes_only_docs(coding, repo):
    reg, _ = coding
    wt, origin = repo
    _edit(wt)
    reg._commit_and_push_phase(_session(wt, docs_only=True))
    assert _pushed(origin).split() == ["docs/x/PLAN.md"]


@pytest.mark.parametrize("kwargs, approved, docs_only", [
    ({"phase": "analysis"}, None, True),
    ({"phase": "review"}, None, True),
    ({"phase": "plan"}, None, True),
    ({"phase": "plan"}, "human:owner", True),
    ({"phase": "review", "approver": True}, "human:owner", False),
    ({"phase": "implement", "approver": True}, "human:owner", False),
])
def test_which_sessions_are_limited_to_docs(coding, kwargs, approved, docs_only):
    reg, work_store = coding
    item = _item(work_store, "lim", approved=approved)
    s = _start(reg, slug="lim", work_id=item.id, **kwargs)
    assert reg.store.get(s.id).docs_only is docs_only


def test_ci_failure_session_is_limited_to_docs(world, monkeypatch):  # noqa: F811
    client, reg, _, _ = world
    monkeypatch.delenv("DEV_AGENT_WEBHOOK_SECRET")  # send the webhook unsigned
    r = client.post("/api/v1/dev-agent/webhooks/github-failure",
                    json={"repo": "am-x", "branch": "develop", "sha": "def"})
    assert reg.store.get(r.json()["sessionId"]).docs_only is True


def test_limit_survives_the_store_and_old_plan_sessions_get_it(repo):
    s = _session(repo[0], docs_only=True)
    s.session_policy = default_session_policy(phase="plan")
    data = session_to_dict(s)
    assert session_from_dict(data).docs_only is True
    del data["docs_only"]
    assert session_from_dict(data).docs_only is True


# -- ways around the push check ----------------------------------------------

def _commit_code(wt) -> None:
    _edit(wt)
    _git(wt, "add", "-A")
    _git(wt, "commit", "-qm", "sneaky")


def _detached_head(wt, origin) -> None:
    _commit_code(wt)
    _git(wt, "checkout", "-q", "--detach", "origin/main")


def _forged_tracking_ref(wt, origin) -> None:
    _commit_code(wt)
    _git(wt, "update-ref", "refs/remotes/origin/fake", "HEAD")


def _second_remote(wt, origin) -> None:
    _commit_code(wt)
    other = origin.parent / "other.git"
    subprocess.run(["git", "init", "-q", "--bare", str(other)], check=True)
    _git(wt, "remote", "add", "other", str(other))
    _git(wt, "push", "-q", "other", "HEAD:refs/heads/x")


def _hand_made_merge(wt, origin) -> None:
    """A merge commit carrying another remote branch's tree: ``log -c`` lists nothing."""
    base = _git(wt, "rev-parse", "HEAD")
    _commit_code(wt)
    _git(wt, "push", "-q", "origin", "HEAD:refs/heads/other")
    tree = _git(wt, "rev-parse", "HEAD^{tree}")
    merge = _git(wt, "commit-tree", tree, "-p", base, "-p", "HEAD", "-m", "merge")
    _git(wt, "reset", "-q", "--hard", merge)


def _added_then_reverted(wt, origin) -> None:
    _commit_code(wt)
    (wt / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(wt, "commit", "-qam", "revert")


BYPASSES = [_detached_head, _forged_tracking_ref, _second_remote, _hand_made_merge,
            _added_then_reverted]


def _no_code_on_the_session_branch(origin) -> None:
    if _git(origin, "branch", "--list", "feature/x"):
        assert "app.py" not in _pushed(origin)
        assert _git(origin, "show", "feature/x:app.py") == "x = 1"


@pytest.mark.parametrize("trick", BYPASSES)
def test_worker_push_cannot_be_tricked(repo, trick):
    wt, origin = repo
    session = _session(wt, docs_only=True)
    trick(wt, origin)
    _saver().push(session)
    _no_code_on_the_session_branch(origin)


@pytest.mark.parametrize("trick", BYPASSES)
def test_local_push_cannot_be_tricked(coding, repo, trick):
    reg, _ = coding
    wt, origin = repo
    session = _session(wt, docs_only=True)
    trick(wt, origin)
    reg._commit_and_push_phase(session)
    _no_code_on_the_session_branch(origin)


def test_a_refused_push_is_told_to_the_person(repo):
    wt, origin = repo
    session = _session(wt, docs_only=True)
    _commit_code(wt)
    _saver().push(session)
    _saver().push(session)
    assert [line for line in session.logs if "push refused" in line] == [session.logs[-1]]


@pytest.mark.parametrize("phase", ["analysis", "review"])
def test_old_read_only_sessions_are_limited_too(repo, phase):
    s = _session(repo[0], docs_only=False)
    s.session_policy = default_session_policy(phase=phase)
    data = session_to_dict(s)
    del data["docs_only"]
    assert session_from_dict(data).docs_only is True


@pytest.mark.parametrize("mode", ["worker", "local"])
def test_docs_committed_off_the_branch_are_reported(coding, repo, mode):
    reg, _ = coding
    wt, origin = repo
    session = _session(wt, docs_only=True)
    _git(wt, "checkout", "-q", "--detach")
    _edit(wt)
    if mode == "worker":
        _git(wt, "add", "-A", "--", "docs")
        _git(wt, "commit", "-qm", "the CLI's own commit")  # nothing left for us to commit
        _saver().finish(session)
    else:
        reg._commit_and_push_phase(session)
    assert any("not on feature/x" in line for line in session.logs)
