"""Default pipeline: plan -> implement -> test -> review -> pr, all required, 2 attempts."""

from __future__ import annotations

from am_dev_agent.adapters.workflow.model import Stage, StageSpec
from am_dev_agent.adapters.workflow.validators import (
    validate_deploy,
    validate_implement,
    validate_plan,
    validate_pr,
    validate_review,
    validate_test,
)

STAGES: tuple[Stage, ...] = ("plan", "implement", "test", "review", "pr", "deploy")
DEFAULT_MAX_ATTEMPTS = 2

_VALIDATORS = {
    "plan": validate_plan,
    "implement": validate_implement,
    "test": validate_test,
    "review": validate_review,
    "pr": validate_pr,
    "deploy": validate_deploy,
}


def default_specs() -> list[StageSpec]:
    """The test stage is required, but the engine auto-skips it when no check
    command is configured (Evidence.check_configured False)."""
    return [
        StageSpec(name=name, required=True, max_attempts=DEFAULT_MAX_ATTEMPTS,
                  validate=_VALIDATORS[name])
        for name in STAGES
    ]
