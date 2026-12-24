"""Role profiles from the amctl catalog (~/.asrax/profiles/*.json) -> extra skills for a task.

amctl is the single source of truth: this module only reads what `am ai sync` installed.
Selection is deterministic: most task_keywords found wins, ties broken by profile id.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from am_dev_agent.shared.config import profiles_catalog_root
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("skill_profiles")

# Cap on skills a profile may add on top of phase pack + keyword rules.
MAX_PROFILE_SKILLS = 4


@dataclass(frozen=True, slots=True)
class Profile:
    id: str
    skills: tuple[str, ...]
    keywords: tuple[str, ...]
    agents_default: tuple[str, ...] = field(default_factory=tuple)


def load_profiles(*, root: Path | None = None) -> dict[str, Profile]:
    base = root or profiles_catalog_root()
    out: dict[str, Profile] = {}
    if not base.is_dir():
        return out
    for path in sorted(base.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("skip unreadable profile %s", path.name)
            continue
        if not isinstance(raw, dict):
            continue
        pid = str(raw.get("id") or path.stem).strip()
        if not pid:
            continue
        out[pid] = Profile(
            id=pid,
            skills=tuple(str(s).strip() for s in raw.get("skills") or [] if str(s).strip()),
            keywords=tuple(
                str(k).strip().lower() for k in raw.get("task_keywords") or [] if str(k).strip()
            ),
            agents_default=tuple(str(a).strip() for a in raw.get("agents_default") or []),
        )
    return out


def _hits(query: str, keywords: tuple[str, ...]) -> int:
    q = query.lower()
    n = 0
    for kw in keywords:
        if re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", q):
            n += 1
    return n


def pick_profile(query: str, profiles: dict[str, Profile]) -> Profile | None:
    """Best profile by keyword hits (>=1). Same query + same catalog => same profile."""
    best: tuple[int, str] | None = None
    for pid in sorted(profiles):
        score = _hits(query or "", profiles[pid].keywords)
        if score <= 0:
            continue
        if best is None or score > best[0]:
            best = (score, pid)
    return profiles[best[1]] if best else None
