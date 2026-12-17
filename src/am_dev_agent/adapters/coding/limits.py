"""Detect that a coding CLI stopped because of a token, usage or rate limit.

Only used on a *non-zero exit*, on the last few lines of output. A running agent that
merely talks about rate limiting in its answer must never be paused by this.
"""

from __future__ import annotations

import re

_LIMIT_RE = re.compile(
    r"(usage limit|rate[ -]?limit|limit (?:reached|exceeded)|quota|out of (?:credits|tokens)"
    r"|insufficient (?:credits|quota)|credit balance|too many requests|\b429\b"
    r"|resource[_ ]exhausted|overloaded|try again (?:later|at)|resets? (?:at|in))",
    re.IGNORECASE,
)

TAIL_LINES = 25


def detect_limit(lines: list[str]) -> str | None:
    """Return the matching line when the tail of the output looks like a limit stop."""
    for line in reversed(lines[-TAIL_LINES:]):
        text = (line or "").strip()
        if text and _LIMIT_RE.search(text):
            return text[:300]
    return None
