"""Autonomy + phase gates for mid-session user asks (not merge — ADR-001)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Literal

from am_dev_agent.adapters.session_policy.skill_router import phase_skill_defaults
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("session_policy")

Autonomy = Literal["ask_always", "recommend", "autonomous"]
Phase = Literal[
    "plan", "analysis", "implement", "write", "build", "test", "review", "pr", "deploy",
    "merge",
]
Gate = Literal["require_approval", "auto_with_recommended", "human_only"]

_VALID_AUTONOMY = frozenset({"ask_always", "recommend", "autonomous"})
_VALID_PHASE = frozenset(
    {"plan", "analysis", "implement", "write", "build", "test", "review", "pr", "deploy", "merge"}
)
_VALID_GATE = frozenset(
    {"require_approval", "auto_with_recommended", "human_only"}
)

_DEFAULT_SKILLS: dict[str, list[str]] = phase_skill_defaults()

_DEFAULT_GATES: dict[str, Gate] = {
    "plan": "require_approval",
    "analysis": "auto_with_recommended",
    "implement": "auto_with_recommended",
    "write": "auto_with_recommended",
    "build": "auto_with_recommended",
    "test": "auto_with_recommended",
    "review": "require_approval",
    "pr": "auto_with_recommended",
    "deploy": "auto_with_recommended",
    "merge": "human_only",
}


@dataclass(slots=True)
class PendingPrompt:
    question: str
    options: list[str]
    recommended: str
    phase: str
    skill: str | None = None
    asked_at: float = field(default_factory=time.time)
    timeout_sec: int = 1800

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "options": list(self.options),
            "recommended": self.recommended,
            "phase": self.phase,
            "skill": self.skill,
            "askedAt": self.asked_at,
            "timeoutSec": self.timeout_sec,
            "expiresAt": self.asked_at + self.timeout_sec,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PendingPrompt:
        opts = [str(o) for o in (data.get("options") or []) if str(o).strip()]
        recommended = str(data.get("recommended") or (opts[0] if opts else "")).strip()
        return cls(
            question=str(data.get("question") or "").strip(),
            options=opts,
            recommended=recommended,
            phase=str(data.get("phase") or "implement"),
            skill=(str(data["skill"]).strip() if data.get("skill") else None),
            asked_at=float(data.get("askedAt") or time.time()),
            timeout_sec=int(data.get("timeoutSec") or 1800),
        )

    @property
    def expired(self) -> bool:
        return time.time() > self.asked_at + self.timeout_sec


@dataclass(slots=True)
class SessionPolicy:
    autonomy: Autonomy = "recommend"
    gates: dict[str, Gate] = field(default_factory=lambda: dict(_DEFAULT_GATES))
    skills: dict[str, list[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in _DEFAULT_SKILLS.items()}
    )
    wait_timeout_sec: int = 1800
    phase: Phase = "implement"
    suggested_skills: list[str] = field(default_factory=list)
    skill_instruction: str = ""
    unavailable_skills: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "autonomy": self.autonomy,
            "gates": dict(self.gates),
            "skills": {k: list(v) for k, v in self.skills.items()},
            "waitTimeoutSec": self.wait_timeout_sec,
            "phase": self.phase,
            "suggestedSkills": list(self.suggested_skills),
            "unavailableSkills": list(self.unavailable_skills),
            "skillInstruction": self.skill_instruction,
        }

    def gate_for(self, phase: str) -> Gate:
        return self.gates.get(phase, "auto_with_recommended")  # type: ignore[return-value]

    def skills_for(self, phase: str) -> list[str]:
        if self.suggested_skills:
            return list(self.suggested_skills)
        return list(self.skills.get(phase) or [])

    def should_wait(self, phase: str) -> bool:
        """Whether an ask in this phase pauses the session for a human."""
        gate = self.gate_for(phase)
        if gate == "human_only":
            return False
        if self.autonomy == "ask_always":
            return True
        if self.autonomy == "autonomous":
            return gate == "require_approval"
        return gate == "require_approval"


def default_session_policy(
    *,
    autonomy: str | None = None,
    phase: str | None = None,
    wait_timeout_sec: int | None = None,
    gates: dict[str, str] | None = None,
    skills: dict[str, list[str]] | None = None,
) -> SessionPolicy:
    auto = (autonomy or "recommend").strip().lower()
    if auto not in _VALID_AUTONOMY:
        auto = "recommend"
    ph = (phase or "implement").strip().lower()
    if ph not in _VALID_PHASE:
        ph = "implement"
    merged_gates: dict[str, Gate] = dict(_DEFAULT_GATES)
    if gates:
        for k, v in gates.items():
            kk = str(k).strip().lower()
            vv = str(v).strip().lower()
            if kk in _VALID_PHASE and vv in _VALID_GATE:
                merged_gates[kk] = vv  # type: ignore[assignment]
    merged_skills = {k: list(v) for k, v in _DEFAULT_SKILLS.items()}
    if skills:
        for k, v in skills.items():
            kk = str(k).strip().lower()
            if kk in _VALID_PHASE and isinstance(v, list):
                merged_skills[kk] = [str(s).strip() for s in v if str(s).strip()]
    timeout = wait_timeout_sec if wait_timeout_sec is not None else 1800
    try:
        timeout = max(60, int(timeout))
    except (TypeError, ValueError):
        timeout = 1800
    return SessionPolicy(
        autonomy=auto,  # type: ignore[arg-type]
        gates=merged_gates,
        skills=merged_skills,
        wait_timeout_sec=timeout,
        phase=ph,  # type: ignore[arg-type]
    )


@dataclass(slots=True)
class AskResolution:
    wait: bool
    choice: str | None
    reason: str


def resolve_ask(
    policy: SessionPolicy,
    *,
    phase: str,
    options: list[str],
    recommended: str,
) -> AskResolution:
    opts = [o.strip() for o in options if o and str(o).strip()]
    rec = (recommended or "").strip()
    if rec and opts and rec not in opts:
        opts = [rec, *opts]
    if not rec and opts:
        rec = opts[0]
    if not opts:
        log.debug("resolve_ask phase=%s reason=no_options", phase)
        return AskResolution(wait=False, choice=None, reason="no_options")
    if policy.should_wait(phase):
        log.info(
            "resolve_ask phase=%s autonomy=%s reason=gate_requires_approval",
            phase,
            policy.autonomy,
        )
        return AskResolution(wait=True, choice=None, reason="gate_requires_approval")
    log.info(
        "resolve_ask phase=%s autonomy=%s reason=auto_recommended",
        phase,
        policy.autonomy,
    )
    return AskResolution(
        wait=False, choice=rec, reason="auto_recommended"
    )
