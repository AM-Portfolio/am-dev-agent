"""Which skills a stage must load, whether they are installed, and whether they were used."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from am_dev_agent.adapters.coding.skill_gate import has_skill

_BY_PHASE = {
    "plan": "am-requirement",
    "implement": "superpowers:test-driven-development",
    "test": "superpowers:verification-before-completion",
    "review": "am-code-review",
}
_BY_TASK = (
    (r"\b(kafka|consumer|topic)\b", "am-kafka"),
    (r"\b(db|database|schema|postgres|migration)\b", "am-db-design"),
    (r"\b(helm|deploy|argocd|gitops)\b", "am-deploy"),
    (r"\b(vault|secret|credential)\b", "am-vault-mappings"),
    (r"\b(api|endpoint|openapi|dto)\b", "am-service-api"),
)


def gate_enabled() -> bool:
    flag = os.environ.get("DEV_AGENT_SKILL_GATE", "1").strip().lower()
    return flag not in {"0", "false", "no", "off"}


def unproven_allowed(phase: str | None) -> bool:
    """Stages a CLI without the Skill-tool gate may run: it is told the skills, with no proof.

    Comma list in DEV_AGENT_SKILL_UNPROVEN_PHASES, default "plan"; empty allows none.
    """
    raw = os.environ.get("DEV_AGENT_SKILL_UNPROVEN_PHASES", "plan")
    return (phase or "").strip().lower() in {p.strip().lower() for p in raw.split(",") if p.strip()}


def required_for(phase: str | None, task: str) -> list[str]:
    """Empty for a phase that is not gated. Our own stage wording adds nothing."""
    base = _BY_PHASE.get((phase or "").strip().lower())
    if base is None:
        return []
    asked = (task or "").split("\n\nStage requirements (", 1)[0]
    return [base] + [name for pattern, name in _BY_TASK if re.search(pattern, asked, re.I)]


def missing_after(session: Any) -> tuple[str, ...]:
    """Required skills with no proof of use. Nothing to prove if the CLI never started."""
    if not gate_enabled() or session.used_skills is None:
        return ()
    required = required_for(session.session_policy.phase, session.task)
    return tuple(s for s in required if not has_skill(session.loaded_skills, s))


def _config_dir(env: dict[str, str]) -> Path:
    if env.get("CLAUDE_CONFIG_DIR"):
        return Path(env["CLAUDE_CONFIG_DIR"])
    home = env.get("HOME") or env.get("USERPROFILE") or str(Path.home())
    return Path(home) / ".claude"


def not_installed(required: list[str], env: dict[str, str]) -> list[str]:
    """What the CLI could not load: skills, or the AM rule files. The repo's own do not count."""
    config = _config_dir(env)
    missing = []
    for name in required:
        plugin, _, skill = name.rpartition(":")
        pattern = (
            f"plugins/cache/*/{plugin}/*/skills/{skill}/SKILL.md" if plugin
            else f"skills/{skill}/SKILL.md"
        )
        found = list(config.glob(pattern))
        if not found:
            missing.append(name)
    if not list(config.glob("rules/**/am-*.md")):
        missing.append(f"AM rules in {config / 'rules'}")
    return missing


def rule_names(env: dict[str, str]) -> list[str]:
    """AM rule files the CLI can load; present, not proof they were followed."""
    return sorted(p.stem for p in _config_dir(env).glob("rules/**/am-*.md"))


def disarming_settings(worktree: str) -> str | None:
    """A repo settings file that could stop the hook from running (it can set env vars)."""
    for name in ("settings.json", "settings.local.json"):
        path = Path(worktree) / ".claude" / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not data.get("env"):
                continue
        except (OSError, ValueError, AttributeError):
            pass  # cannot tell what it does
        return f".claude/{name}"
    return None
