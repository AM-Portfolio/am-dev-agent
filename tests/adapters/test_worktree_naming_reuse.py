from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager
from am_dev_agent.adapters.git_worktree.naming import (
    branch_for,
    derive_slug,
    kind_for,
)
from am_dev_agent.adapters.session_policy import output_contract
from am_dev_agent.adapters.session_policy.policy import default_session_policy
from am_dev_agent.shared.errors import BadRequestError


def test_naming_kind_and_slug() -> None:
    assert kind_for("fix qa") == "fix"
    assert kind_for("add a feature") == "feature"
    assert branch_for("fix", derive_slug("fix qa")) == "fix/qa"
    assert branch_for("feature", derive_slug("Add Login Endpoint!")) == "feature/add-login-endpoint"
    assert derive_slug("anything", "My Slug") == "my-slug"
    long_a = derive_slug("implement " + "alpha " * 20)
    long_b = derive_slug("implement " + "alpha " * 20 + "beta")
    assert len(long_a) <= 40 and long_a != long_b  # hash keeps truncated slugs distinct
    assert derive_slug("!!!") == "task"


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    )
    return out.stdout.strip()


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    repo = tmp_path / "demo"
    repo.mkdir()
    _git(repo, "init", "-b", "develop")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo


def test_manager_reuses_instead_of_duplicating(tmp_path: Path, clone: Path) -> None:
    mgr = GitWorktreeManager(root=tmp_path, enabled=True, base_branch="develop")
    first = mgr.create(repo="demo", session_id="code-aaa", task="add login")
    assert first.branch == "feature/add-login" and not first.reused
    wt_name = Path(first.worktree_path).name
    assert wt_name.startswith("demo-") and wt_name.endswith("-add-login")
    assert Path(first.worktree_path).parent == tmp_path / ".worktrees"

    second = mgr.create(repo="demo", session_id="code-bbb", task="add login")
    assert second.reused and second.worktree_path == first.worktree_path
    assert _git(clone, "worktree", "list").count(wt_name) == 1

    other = mgr.create(repo="demo", session_id="code-ccc", task="add logout")
    assert other.worktree_path != first.worktree_path


def test_manager_attaches_existing_branch_without_worktree(
    tmp_path: Path, clone: Path
) -> None:
    mgr = GitWorktreeManager(root=tmp_path, enabled=True, base_branch="develop")
    info = mgr.create(repo="demo", session_id="code-aaa", task="add login")
    mgr.remove(repo_root=info.repo_root, worktree_path=info.worktree_path)
    assert _git(clone, "branch", "--list", "feature/add-login")  # branch kept

    again = mgr.create(repo="demo", session_id="code-bbb", task="add login")
    assert not again.reused and again.branch == info.branch
    assert Path(again.worktree_path).is_dir()


def test_manager_rejects_unregistered_dir(tmp_path: Path, clone: Path) -> None:
    from am_dev_agent.adapters.git_worktree.naming import worktree_dir_for

    (tmp_path / ".worktrees" / worktree_dir_for("add-login", repo="demo")).mkdir(parents=True)
    mgr = GitWorktreeManager(root=tmp_path, enabled=True, base_branch="develop")
    with pytest.raises(BadRequestError):
        mgr.create(repo="demo", session_id="code-aaa", task="add login")


def test_registry_live_conflict_then_takeover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEV_AGENT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("DEV_AGENT_CODING_DRY_RUN", "1")
    monkeypatch.setenv("DEV_AGENT_OPENHANDS_LOCAL", "1")
    monkeypatch.setenv("DEV_AGENT_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("DEV_AGENT_WORKTREE_ENABLED", "0")
    monkeypatch.setenv("DEV_AGENT_REPO_PARALLEL_MAX", "5")
    reg = CodingBackendRegistry()
    a = reg.start_session(
        backend="openhands", task="add login", requester="t", repo="demo", phase="plan"
    )
    assert a.branch == "feature/add-login" and a.slug == "add-login"
    with pytest.raises(BadRequestError, match=a.id):
        reg.start_session(
            backend="openhands", task="add login", requester="t", repo="demo"
        )
    b = reg.start_session(
        backend="openhands", task="add logout", requester="t", repo="demo"
    )
    assert b.worktree_path != a.worktree_path

    a.status = "coding_done"  # plan finished -> implement takes the same worktree
    reg.store.put(a)
    c = reg.start_session(
        backend="openhands", task="add login", requester="t", repo="demo"
    )
    assert c.worktree_path == a.worktree_path and c.branch == a.branch
    reg.cancel_session(a.id)  # c still live -> worktree must survive
    assert Path(c.worktree_path or "").is_dir()


def _session(phase: str, wt: Path | None, slug: str = "add-login") -> CodingSession:
    now = time.time()
    s = CodingSession(
        id="code-x", backend="codex", task="t", status="coding_done", requester="t",
        created_at=now, updated_at=now, branch=f"feature/{slug}", slug=slug,
        worktree_path=str(wt) if wt else None,
    )
    s.session_policy = default_session_policy(phase=phase)
    return s


def test_result_line_parsing_and_normalising() -> None:
    line = (
        'DEV_AGENT_RESULT: {"review":{"verdict":"request-changes","findings":'
        '[{"severity":"blocker","file":"a.py:3","summary":"leak"},'
        '{"severity":"???","summary":"x"}]}}'
    )
    payload = output_contract.parse_result_payload(line)
    assert payload is not None
    env = output_contract.normalize(_session("review", None), payload, source="cli")
    assert env is not None and env["kind"] == "review" and env["plan"] is None
    assert env["review"]["verdict"] == "request-changes"
    assert [f["severity"] for f in env["review"]["findings"]] == ["Blocker", "Minor"]
    assert output_contract.parse_result_payload("DEV_AGENT_RESULT: {nope") is None
    assert output_contract.normalize(_session("implement", None), payload, source="cli") is None


def test_plan_fallback_reads_pack(tmp_path: Path) -> None:
    pack = tmp_path / "docs" / "add-login"
    pack.mkdir(parents=True)
    (pack / "TODO.md").write_text("- [x] ingest\n- [ ] draw\n", encoding="utf-8")
    (pack / "PLAN.md").write_text(
        "| Delivery rating | `9/10` |\n| Design rating | 8/10 |\n"
        "| Scorecard overall | 9.5/10 |\n| Agent satisfied | `yes` |\n",
        encoding="utf-8",
    )
    s = _session("plan", tmp_path)
    env = output_contract.finalize(s)
    assert env is not None and env["source"] == "fallback"
    plan = env["plan"]
    assert plan["todo"] == [
        {"text": "ingest", "done": True},
        {"text": "draw", "done": False},
    ]
    assert plan["scores"] == {"delivery": 9.0, "design": 8.0, "overall": 9.5}
    assert plan["agentSatisfied"] is True and "PLAN.md" in plan["files"]


def test_review_fallback_reads_log() -> None:
    s = _session("review", None)
    s.logs = ["Verdict: approve-with-nits", "- **Minor**: naming in src/a.py:12"]
    env = output_contract.finalize(s)
    assert env is not None
    assert env["review"]["verdict"] == "approve-with-nits"
    assert env["review"]["findings"][0]["severity"] == "Minor"


def test_contract_text_tells_agent_to_update_existing_pack(tmp_path: Path) -> None:
    (tmp_path / "docs" / "add-login").mkdir(parents=True)
    (tmp_path / "docs" / "add-login" / "PLAN.md").write_text("x", encoding="utf-8")
    text = output_contract.contract_text("plan", slug="add-login", worktree_path=str(tmp_path))
    assert text and "UPDATE it in place" in text and "DEV_AGENT_RESULT" in text
    fresh = output_contract.contract_text("plan", slug="other", worktree_path=str(tmp_path))
    assert fresh and "create it from the templates" in fresh
    assert output_contract.contract_text("implement", slug="x", worktree_path=None) is None
