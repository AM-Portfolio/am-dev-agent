from __future__ import annotations

import json
from pathlib import Path

from am_dev_agent.adapters.session_policy.profiles import (
    MAX_PROFILE_SKILLS,
    load_profiles,
    pick_profile,
)
from am_dev_agent.adapters.session_policy.skill_router import suggest_skills


def _write(root: Path, pid: str, skills: list[str], kw: list[str]) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{pid}.json").write_text(
        json.dumps({"id": pid, "skills": skills, "task_keywords": kw}), encoding="utf-8"
    )


def test_missing_dir_gives_no_profiles(tmp_path: Path) -> None:
    assert load_profiles(root=tmp_path / "nope") == {}


def test_best_keyword_hits_wins_and_ties_break_by_id(tmp_path: Path) -> None:
    _write(tmp_path, "b", ["s-b"], ["gitops", "cluster"])
    _write(tmp_path, "a", ["s-a"], ["gitops"])
    profiles = load_profiles(root=tmp_path)
    assert pick_profile("fix gitops cluster drift", profiles).id == "b"
    assert pick_profile("gitops only", profiles).id == "a"  # 1 hit each -> id order
    assert pick_profile("unrelated words", profiles) is None


def test_keyword_is_whole_word(tmp_path: Path) -> None:
    _write(tmp_path, "x", ["s"], ["ui"])
    assert pick_profile("build the guide", load_profiles(root=tmp_path)) is None


def test_profile_skills_appended_after_rules_and_capped(tmp_path: Path) -> None:
    extra = [f"p{i}" for i in range(10)]
    _write(tmp_path, "role", extra, ["widget"])
    s = suggest_skills("widget work", profiles=load_profiles(root=tmp_path))
    assert s.profile == "role"
    added = [x for x in s.suggested_skills if x.startswith("p")]
    assert added == extra[:MAX_PROFILE_SKILLS]


def test_same_input_same_output(tmp_path: Path) -> None:
    _write(tmp_path, "role", ["p1", "p2"], ["widget"])
    prof = load_profiles(root=tmp_path)
    runs = {tuple(suggest_skills("widget kafka", profiles=prof).suggested_skills) for _ in range(20)}
    assert len(runs) == 1


def test_profile_skills_filtered_by_available(tmp_path: Path) -> None:
    _write(tmp_path, "role", ["have", "gone"], ["widget"])
    s = suggest_skills("widget", available={"have"}, profiles=load_profiles(root=tmp_path))
    assert "have" in s.suggested_skills and "gone" in s.unavailable
