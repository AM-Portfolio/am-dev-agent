"""Cost, turns and duration of a run, read from the CLI's stream-json result line."""

from __future__ import annotations

import json
from typing import Any

_KEYS = {"cost_usd": "total_cost_usd", "turns": "num_turns", "duration_ms": "duration_ms"}


def result_facts(line: str) -> dict[str, Any] | None:
    """The numbers on a `result` line, None for any other line."""
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("type") != "result":
        return None
    return {k: obj.get(source) for k, source in _KEYS.items()}


def add_facts(session: Any, facts: dict[str, Any]) -> None:
    """Add one CLI run to the session; a missing value leaves the field as it was."""
    for key, value in facts.items():
        if isinstance(value, (int, float)):
            setattr(session, key, (getattr(session, key) or 0) + value)
