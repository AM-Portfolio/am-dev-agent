"""The whole prompt must reach the CLI, including every line of it."""

from __future__ import annotations

import os
import sys
import time

import pytest

from am_dev_agent.adapters.coding.remote_session import new_remote_session
from am_dev_agent.adapters.coding.runtime import CodingRuntime
from am_dev_agent.adapters.workflow.service import stage_instruction

PROMPT = 'add a "add" function & keep it tiny\n\nStage requirements (plan): write 100% of docs/x/PLAN.md'


@pytest.mark.skipif(os.name != "nt", reason="batch launchers exist only on Windows")
def test_every_line_reaches_a_batch_launcher(tmp_path, monkeypatch):
    got = tmp_path / "got.txt"
    (tmp_path / "cap.py").write_text(
        "import sys, pathlib\n"
        "data = ' '.join(sys.argv[1:]) + sys.stdin.buffer.read().decode('utf-8').replace(chr(13), str())\n"
        f"pathlib.Path(r'{got}').write_text(data, encoding='utf-8')\n",
        encoding="utf-8",
    )
    launcher = tmp_path / "claude.cmd"
    launcher.write_text(f'@"{sys.executable}" "%~dp0cap.py" %*\n', encoding="utf-8")
    monkeypatch.setenv("DEV_AGENT_CLAUDE_BIN", str(launcher))
    session = new_remote_session(
        session_id="code-prompt", backend="claude-code", task=PROMPT,
        requester="u", repo=None, slug="x",
    )
    session.worktree_path = str(tmp_path)

    CodingRuntime().spawn(session)

    for _ in range(100):
        if got.exists() and got.stat().st_size:
            break
        time.sleep(0.1)
    assert PROMPT in got.read_text(encoding="utf-8").replace("\r\n", "\n")


def test_the_plan_stage_says_not_to_change_code():
    assert "Do not change code" in stage_instruction("plan", "x")


def test_the_plan_may_only_list_work_the_coding_session_can_finish():
    """Seen for real: "User approves PLAN.md" in TODO.md fails the implement stage for ever."""
    text = stage_instruction("plan", "x")
    assert "only work the implementing session can finish itself" in text
