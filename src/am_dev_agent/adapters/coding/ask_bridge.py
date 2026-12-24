"""Parse CLI event lines for structured ask payloads → submit_ask."""

from __future__ import annotations

import json
import re
from typing import Any

_ASK_RE = re.compile(r"DEV_AGENT_ASK\s*[:=]\s*(\{.*\})\s*$")


def parse_ask_payload(line: str) -> dict[str, Any] | None:
    """Extract ask JSON from a stdout line.

    Expected shape:
      DEV_AGENT_ASK: {"question":"...","options":["a","b"],"recommended":"a","phase":"plan","reason":"..."}
    """
    text = (line or "").strip()
    if not text:
        return None
    m = _ASK_RE.search(text)
    raw = None
    if m:
        raw = m.group(1)
    elif text.startswith("{") and '"question"' in text and '"options"' in text:
        raw = text
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    q = str(data.get("question") or "").strip()
    opts = data.get("options")
    if not q or not isinstance(opts, list) or not opts:
        return None
    return {
        "question": q,
        "options": [str(o).strip() for o in opts if str(o).strip()],
        "recommended": (str(data.get("recommended") or "").strip() or None),
        "phase": (str(data.get("phase") or "").strip() or None),
        "skill": (str(data.get("skill") or "").strip() or None),
        "reason": str(data.get("reason") or "").strip(),
    }
