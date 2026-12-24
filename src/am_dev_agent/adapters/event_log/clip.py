"""Size cap shared by every event log implementation."""

from __future__ import annotations

import json
from typing import Any

MAX_EVENT_BYTES = 64 * 1024
_RESERVE = 64  # room for the "ts" key added when the row is stored or read


def _size(event: dict[str, Any]) -> int:
    return len(json.dumps(event, ensure_ascii=False).encode("utf-8"))


def _strip_nul(value: Any) -> Any:
    """jsonb rejects \\u0000, so drop NUL from every string, recursively."""
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, dict):
        return {k: _strip_nul(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_nul(v) for v in value]
    return value


def clip_event(event: dict[str, Any], limit: int = MAX_EVENT_BYTES) -> dict[str, Any]:
    """Return the event unchanged if it fits, else a copy with the longest strings
    truncated and "truncated": True. Keys are always kept."""
    event = _strip_nul(event)
    budget = limit - _RESERVE
    if _size(event) <= budget:
        return event
    out = dict(event)
    out["truncated"] = True
    while (excess := _size(out) - budget) > 0:
        keys = [k for k in out if k != "truncated" and out[k] != ""]
        if not keys:
            break
        key = max(keys, key=lambda k: _size({k: out[k]}))
        if isinstance(out[key], list) and len(out[key]) > 1:
            out[key] = out[key][: len(out[key]) * 3 // 4]  # readers need a list to stay a list
            continue
        value = out[key] if isinstance(out[key], str) else json.dumps(out[key], ensure_ascii=False)
        out[key] = value[: max(0, len(value) - excess)]  # always shorter, so this ends
    return out
