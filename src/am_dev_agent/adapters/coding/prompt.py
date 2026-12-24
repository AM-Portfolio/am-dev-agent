"""The text a coding CLI is given: skill instructions and output contract, then the task.

The CLI reads only its prompt. An environment variable is not enough.
"""

from __future__ import annotations

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.session_policy.output_contract import contract_text
from am_dev_agent.adapters.session_policy.skill_router import (
    SKILL_ROUTING_INSTRUCTION,
    suggest_skills,
)


def _brief(session: CodingSession) -> str:
    """For sessions nothing prepared (worker stage launches, CI failures)."""
    phase = session.session_policy.phase
    skills = session.session_policy.suggested_skills or suggest_skills(
        session.task, phase=phase
    ).suggested_skills
    parts = ["## Skill routing (mandatory)", SKILL_ROUTING_INSTRUCTION.rstrip()]
    if skills:
        parts.append("## suggestedSkills\n" + "\n".join(f"- {s}" for s in skills))
    contract = contract_text(phase, slug=session.slug, worktree_path=session.worktree_path)
    if contract:
        parts.append(contract.rstrip())
    return "\n\n".join(parts)


_SEED_LIMIT = 12000


def _seeded(session: CodingSession) -> str:
    """The prepared context. When it must be cut, skills and contract go in front first."""
    seed = (session.context_seed or "").strip()
    if len(seed) <= _SEED_LIMIT:
        return seed
    return f"{_brief(session)}\n\n{seed[:_SEED_LIMIT]}"


def build_prompt(session: CodingSession, task: str) -> str:
    brief = _seeded(session) or _brief(session)
    return f"{brief}\n\n## Task\n{task}"
