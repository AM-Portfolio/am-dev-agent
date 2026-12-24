"""Questions autopilot never answers: approvals, the PR, and anything destructive or shared."""

from __future__ import annotations

import re

_APPROVAL_GATES = frozenset({"require_approval", "human_only"})
# A word list, so a mildly worded destructive choice is missed; hooks and permissions still apply.
_RISKY = re.compile(
    r"\b(delet\w*|remov\w*|destroy\w*|wipe\w*|drop\w*|forc\w*|reset\w*|truncat\w*|purg\w*|overwrit\w*|merg\w*|deploy\w*|prod|production|preprod)\b",
    re.IGNORECASE,
)


def is_stop(*, gate: str, phase: str, question: str, options: list[str]) -> bool:
    return gate in _APPROVAL_GATES or phase == "pr" or bool(_RISKY.search(" ".join([question, *options])))


ASK_INSTRUCTION = (
    "\n## Choices (autopilot is on)\n"
    "When you pick between real options, print one line, then carry on with your pick:\n"
    'DEV_AGENT_ASK: {"question":"...","options":["a","b"],"recommended":"a","reason":"..."}\n'
    "If the question or any option deletes, drops, resets, forces, overwrites, merges or deploys, "
    "or touches preprod or prod, do not do it: print the line and end your turn.\n"
)


def can_autopilot(*, autonomy: str, gate: str, phase: str) -> bool:
    """Whether a question in this stage can be answered without a person."""
    return autonomy == "autonomous" and gate not in _APPROVAL_GATES and phase != "pr"
