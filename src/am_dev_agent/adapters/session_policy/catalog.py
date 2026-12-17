"""Live scan of ~/.asrax/skills/*/SKILL.md (AM catalog)."""

from __future__ import annotations

from pathlib import Path

from am_dev_agent.shared.config import skills_catalog_root


def list_available_skills(*, root: Path | None = None) -> set[str]:
    base = root or skills_catalog_root()
    if not base.is_dir():
        return set()
    names: set[str] = set()
    for child in base.iterdir():
        if not child.is_dir():
            continue
        skill_md = child / "SKILL.md"
        if skill_md.is_file():
            names.add(child.name)
    return names
