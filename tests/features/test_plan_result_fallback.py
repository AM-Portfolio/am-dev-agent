"""A plan's tasks come from TODO.md when the CLI's result line carries none."""

from __future__ import annotations

import pytest

from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.session_policy import output_contract
from am_dev_agent.adapters.session_policy.policy import default_session_policy


def _finished(tmp_path, payload):
    (tmp_path / "docs" / "x").mkdir(parents=True)
    (tmp_path / "docs" / "x" / "TODO.md").write_text("- [ ] add it\n- [ ] test it\n", encoding="utf-8")
    s = new_remote_session(
        session_id="code-p", backend="claude-code", task="t", requester="u", repo="am-x", slug="x"
    )
    s.session_policy = default_session_policy(phase="plan")
    s.worktree_path = str(tmp_path)
    s.result = output_contract.normalize(s, payload, source="cli")
    return output_contract.finalize(s)


@pytest.mark.parametrize("payload", [
    {"stage": "plan", "status": "awaiting_approval"},  # what Claude really sent
    {"plan": {"todo": []}},
    {"plan": {"todo": ["add it"]}},
])
def test_tasks_are_read_from_todo_md(tmp_path, payload):
    todo = _finished(tmp_path, payload)["plan"]["todo"]
    assert [t["text"] for t in todo] == ["add it", "test it"]


def test_tasks_the_cli_listed_are_kept(tmp_path):
    result = _finished(tmp_path, {"plan": {"todo": [{"text": "theirs", "done": False}]}})
    assert [t["text"] for t in result["plan"]["todo"]] == ["theirs"]
