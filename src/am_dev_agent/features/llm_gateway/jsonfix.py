"""Pull one JSON object out of a CLI answer that may wrap it in prose or a code fence."""

from __future__ import annotations

import json
import re

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json_object(text: str) -> str | None:
    """Return the first JSON object in `text` as compact JSON, or None."""
    candidates = [text.strip()] + [m.strip() for m in _FENCE.findall(text)]
    decoder = json.JSONDecoder()
    for chunk in candidates:
        try:
            value = json.loads(chunk)
            if isinstance(value, dict):
                return json.dumps(value, ensure_ascii=False)
        except ValueError:
            pass
        for start in (i for i, ch in enumerate(chunk) if ch == "{"):
            try:
                value, _ = decoder.raw_decode(chunk[start:])
            except ValueError:
                continue
            if isinstance(value, dict):
                return json.dumps(value, ensure_ascii=False)
    return None
