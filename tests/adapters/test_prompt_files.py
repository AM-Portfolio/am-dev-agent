from __future__ import annotations

from pathlib import Path

import pytest

from am_dev_agent.adapters.session_policy.prompt_files import load_prompt, prompts_dir


def test_load_prompt_substitutes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEV_AGENT_PROMPTS_DIR", str(tmp_path))
    (tmp_path / "x.md").write_text("hi {name}", encoding="utf-8")
    assert load_prompt("x", name="a") == "hi a"


def test_load_prompt_keeps_other_braces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEV_AGENT_PROMPTS_DIR", str(tmp_path))
    (tmp_path / "j.md").write_text('{"a":{"b":1}} {slug}', encoding="utf-8")
    assert load_prompt("j", slug="s") == '{"a":{"b":1}} s'


def test_load_prompt_missing_file_names_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEV_AGENT_PROMPTS_DIR", str(tmp_path))
    with pytest.raises(FileNotFoundError, match="nope.md"):
        load_prompt("nope")


def test_load_prompt_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEV_AGENT_PROMPTS_DIR", str(tmp_path))
    assert prompts_dir() == tmp_path.resolve()


def test_prompts_are_package_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEV_AGENT_PROMPTS_DIR", raising=False)
    import am_dev_agent

    expected = Path(am_dev_agent.__file__).parent / "prompts"
    assert prompts_dir() == expected.resolve()
    for name in (
        "skill_routing",
        "plan_contract",
        "review_contract",
        "work_rules",
        "observability",
        "resume_short",
        "resume_handoff_header",
    ):
        assert (expected / f"{name}.md").is_file(), name
