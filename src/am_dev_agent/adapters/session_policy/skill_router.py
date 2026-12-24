"""Map an incoming task query to AM skills + the mandatory skill-use instruction."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from am_dev_agent.adapters.session_policy.profiles import (
    MAX_PROFILE_SKILLS,
    Profile,
    pick_profile,
)
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("skill_router")

# Stable instruction injected into context_seed (do not reshuffle wording lightly —
# provider prompt caches key off this prefix).
SKILL_ROUTING_INSTRUCTION = """Before planning or executing any engineering task:

1. Inspect available Skills.
2. Identify Skills relevant to the task.
3. Read and follow their instructions.
4. If multiple Skills apply, combine their workflows.
5. Do not skip a relevant Skill just because the task description is short.
6. Do not load unrelated Skills.
7. If a required Skill is unavailable, report it rather than pretending to use it.

Use the suggestedSkills list for this session as the primary set; add others only when the query clearly needs them.
"""

# Phase defaults — baseline packs when the query does not add more.
_PHASE_SKILLS: dict[str, list[str]] = {
    "plan": [
        "am-requirement",
        "superpowers:brainstorming",
        "superpowers:writing-plans",
        "superpowers:using-git-worktrees",
    ],
    "analysis": [
        "am-code-intelligence",
        "am-repo-catalog",
        "superpowers:systematic-debugging",
    ],
    "implement": [
        "am-service-api",
        "am-repo-structure",
        "am-code-review",
    ],
    "write": [
        "am-requirement",
        "am-repo-structure",
    ],
    "build": [
        "am-service-api",
        "am-run-in-terminal",
        "am-repo-structure",
    ],
    "test": [
        "superpowers:test-driven-development",
        "am-qa-playwright",
        "superpowers:verification-before-completion",
    ],
    "review": [
        "am-code-review",
        "superpowers:requesting-code-review",
        "superpowers:verification-before-completion",
    ],
    "merge": [],
}

# Keyword → skills (additive). First matching phase hint can also shift phase.
_QUERY_RULES: list[tuple[re.Pattern[str], list[str], str | None]] = [
    (re.compile(r"\b(plan|spec|requirement|brainstorm|design doc)\b", re.I), ["am-requirement", "superpowers:writing-plans"], "plan"),
    (re.compile(r"\b(review|pr review|code review|critique)\b", re.I), ["am-code-review", "superpowers:requesting-code-review"], "review"),
    (re.compile(r"\b(test|pytest|playwright|e2e|tdd|coverage)\b", re.I), ["superpowers:test-driven-development", "am-qa-playwright"], "test"),
    (re.compile(r"\b(openapi|api|dto|endpoint|contract|sdk)\b", re.I), ["am-service-api", "am-specs-contract-quality"], "implement"),
    (re.compile(r"\b(gitops|argocd|helm|deploy|kind|fleet)\b", re.I), ["am-gitops", "am-deploy", "am-kind-fleet"], "implement"),
    (re.compile(r"\b(vault|secret|credential)\b", re.I), ["am-vault-mappings"], None),
    (re.compile(r"\b(kafka|topic|consumer)\b", re.I), ["am-kafka"], None),
    (re.compile(r"\b(temporal|workflow)\b", re.I), ["am-temporal"], None),
    (re.compile(r"\b(db|schema|postgres|migration)\b", re.I), ["am-db-design"], None),
    (re.compile(r"\b(mcp|hub|tool)\b", re.I), ["am-mcp"], None),
    (re.compile(r"\b(ui|frontend|flutter|jarvis|stitch)\b", re.I), ["am-flutter-ui", "am-modern-ui-preview", "am-stitch"], "implement"),
    (re.compile(r"\b(debug|bug|fix|root.?cause|incident)\b", re.I), ["superpowers:systematic-debugging"], "analysis"),
    (re.compile(r"\b(write|docs|readme|adr|document)\b", re.I), ["am-requirement"], "write"),
    (re.compile(r"\b(build|compile|package|bake)\b", re.I), ["am-run-in-terminal"], "build"),
    (re.compile(r"\b(postman|collection)\b", re.I), ["am-postman"], None),
    (re.compile(r"\b(architecture|diagram|drawio|archify)\b", re.I), ["am-architecture-drawio", "am-archify-present"], "plan"),
    (re.compile(r"\b(catalog|repo.?map|gitnexus)\b", re.I), ["am-repo-catalog", "am-code-intelligence"], "analysis"),
]

_KNOWN_PHASES = frozenset(_PHASE_SKILLS.keys())


@dataclass(slots=True)
class SkillSuggestion:
    phase: str
    suggested_skills: list[str]
    profile: str | None = None
    matched_rules: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)
    instruction: str = SKILL_ROUTING_INSTRUCTION

    def to_dict(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "profile": self.profile,
            "suggestedSkills": list(self.suggested_skills),
            "matchedRules": list(self.matched_rules),
            "unavailable": list(self.unavailable),
            "instruction": self.instruction,
        }


def infer_phase(query: str, *, explicit_phase: str | None = None) -> str:
    if explicit_phase and explicit_phase.strip().lower() in _KNOWN_PHASES:
        return explicit_phase.strip().lower()
    q = query or ""
    for pattern, _skills, phase_hint in _QUERY_RULES:
        if phase_hint and pattern.search(q):
            return phase_hint
    return "implement"


def suggest_skills(
    query: str,
    *,
    phase: str | None = None,
    available: set[str] | None = None,
    extra_phase_skills: dict[str, list[str]] | None = None,
    profiles: dict[str, Profile] | None = None,
) -> SkillSuggestion:
    """Combine phase pack + query keyword hits; optionally filter to available catalog."""
    # Route on what was asked, not on the stage instructions we appended to it.
    query = (query or "").split("\n\nStage requirements (", 1)[0]
    ph = infer_phase(query, explicit_phase=phase)
    packs = dict(_PHASE_SKILLS)
    if extra_phase_skills:
        for k, v in extra_phase_skills.items():
            if k in packs and isinstance(v, list) and v:
                packs[k] = [str(s).strip() for s in v if str(s).strip()]

    ordered: list[str] = []
    seen: set[str] = set()
    matched: list[str] = []

    def _add(name: str) -> None:
        n = name.strip()
        if not n or n in seen:
            return
        seen.add(n)
        ordered.append(n)

    for s in packs.get(ph, []):
        _add(s)

    q = query or ""
    for pattern, skills, _hint in _QUERY_RULES:
        if pattern.search(q):
            matched.append(pattern.pattern)
            for s in skills:
                _add(s)

    chosen = pick_profile(q, profiles) if profiles else None
    if chosen is not None:
        added = 0
        for s in chosen.skills:
            if added >= MAX_PROFILE_SKILLS:
                break
            installed = available is None or s.strip() in available or ":" in s
            if s.strip() and s.strip() not in seen:
                _add(s)
                added += installed  # an uninstalled one is reported, not counted

    unavailable: list[str] = []
    if available is not None:
        filtered: list[str] = []
        for s in ordered:
            # "plugin:skill" lives in the CLI's home, which this listing cannot see.
            if s in available or ":" in s:
                filtered.append(s)
            else:
                unavailable.append(s)
        ordered = filtered

    log.info(
        "suggest_skills phase=%s skills=%s unavailable=%s matched_rules=%s",
        ph,
        ordered,
        unavailable,
        len(matched),
    )
    return SkillSuggestion(
        phase=ph,
        suggested_skills=ordered,
        profile=chosen.id if chosen else None,
        matched_rules=matched,
        unavailable=unavailable,
    )


def phase_skill_defaults() -> dict[str, list[str]]:
    return {k: list(v) for k, v in _PHASE_SKILLS.items()}
