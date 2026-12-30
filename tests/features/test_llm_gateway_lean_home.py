"""The gateway runs the CLIs in a small HOME that holds the logins only (less to load per call = faster)."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from am_dev_agent.features.llm_gateway.commands import build_call
from am_dev_agent.features.llm_gateway.lean_home import LeanHome
from am_dev_agent.features.llm_gateway.runner import RunResult
from am_dev_agent.features.llm_gateway.service import GatewayService
from am_dev_agent.features.llm_gateway.state import GatewayState


def _put(root: Path, rel: str, text: str = "x") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


@pytest.fixture
def volume(tmp_path):
    vol = tmp_path / "vol"
    _put(vol, ".config/cursor/auth.json", "cursor-login")
    _put(vol, ".cursor/cli-config.json", "{}")
    _put(vol, ".cursor/skills/am-x/SKILL.md")
    _put(vol, ".cursor/rules/r.md")
    _put(vol, ".cursor/mcp.json", "{}")
    _put(vol, ".gemini/antigravity-cli/installation_id", "id")
    _put(vol, ".gemini/antigravity-cli/skills/s/SKILL.md")
    _put(vol, ".gemini/config/mcp_config.json", "{}")
    _put(vol, ".gemini/config/config.json", "{}")
    _put(vol, ".gemini/antigravity-cli/conversation_summaries.db", "db")
    _put(vol, ".claude/.credentials.json", "claude-login")
    _put(vol, ".codex/auth.json", "codex-login")
    return vol


def _names(home: Path) -> set[str]:
    return {p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file()}


def test_only_the_backends_login_files_are_copied(volume, tmp_path):
    home = tmp_path / "home"
    lean = LeanHome(volume, home)
    lean.sync_in("cursor")
    lean.sync_in("antigravity")
    assert _names(home) == {
        ".config/cursor/auth.json",
        ".cursor/cli-config.json",
        ".gemini/antigravity-cli/installation_id",
        ".gemini/config/config.json",
    }  # no skills, rules, MCP config, database; no claude or codex login


def test_a_new_login_on_the_volume_reaches_the_next_call(volume, tmp_path):
    home = tmp_path / "home"
    lean = LeanHome(volume, home)
    lean.sync_in("cursor")
    newer = _put(volume, ".config/cursor/auth.json", "re-login")
    os.utime(newer, (time.time() + 5, time.time() + 5))
    assert lean.sync_in("cursor") == 1
    assert (home / ".config/cursor/auth.json").read_text(encoding="utf-8") == "re-login"


def test_a_refreshed_token_goes_back_but_new_files_do_not(volume, tmp_path):
    home = tmp_path / "home"
    lean = LeanHome(volume, home)
    lean.sync_in("cursor")
    auth = home / ".config/cursor/auth.json"
    auth.write_text("refreshed", encoding="utf-8")
    os.utime(auth, (time.time() + 10, time.time() + 10))
    _put(home, ".config/cursor/new-file.json")
    assert lean.sync_back("cursor") == 1
    assert (volume / ".config/cursor/auth.json").read_text(encoding="utf-8") == "refreshed"
    assert not (volume / ".config/cursor/new-file.json").exists()


def test_an_unreadable_source_does_not_crash_the_call(tmp_path):
    lean = LeanHome(tmp_path / "missing", tmp_path / "home")
    assert lean.sync_in("cursor") == 0 and lean.sync_back("cursor") == 0


def test_the_cli_runs_with_the_lean_home_and_the_login_copy(volume, monkeypatch, tmp_path):
    monkeypatch.setenv("DEV_AGENT_GATEWAY_LOGIN_SRC", str(volume))
    monkeypatch.setenv("XDG_CONFIG_HOME", "/somewhere/else")
    seen: dict = {}

    def runner(call, *, timeout, env, cwd):
        seen["home"], seen["xdg"] = env["HOME"], env.get("XDG_CONFIG_HOME")
        seen["has_login"] = (Path(env["HOME"]) / ".config/cursor/auth.json").is_file()
        seen["has_skills"] = (Path(env["HOME"]) / ".cursor/skills").exists()
        return RunResult(0, "answer")

    svc = GatewayService(runner=runner, state=GatewayState(clock=time.time, path=None))
    assert svc._ask("cursor", "cursor-agent", "hi") == "answer"
    assert seen["home"] != str(volume) and seen["xdg"] is None
    assert seen["has_login"] and not seen["has_skills"]


def test_without_a_login_source_the_cli_keeps_the_normal_home(monkeypatch):
    monkeypatch.delenv("DEV_AGENT_GATEWAY_LOGIN_SRC", raising=False)
    monkeypatch.setenv("HOME", "/home/node")
    seen: dict = {}
    svc = GatewayService(
        runner=lambda call, *, timeout, env, cwd: seen.setdefault("home", env["HOME"]) and RunResult(0, "ok"),
        state=GatewayState(clock=time.time, path=None),
    )
    svc._ask("cursor", "cursor-agent", "hi")
    assert seen["home"] == "/home/node"


def test_a_model_can_be_chosen_per_cli():
    assert "--model" not in build_call("cursor", "cursor-agent", "hi").argv
    assert build_call("cursor", "cursor-agent", "hi", "fast-one").argv[-2:] == ["--model", "fast-one"]
    assert build_call("antigravity", "agy", "hi", "fast-one").argv[-2:] == ["--model", "fast-one"]
