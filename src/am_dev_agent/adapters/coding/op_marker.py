"""One-shot op marker rules shared by the API, the dispatch loop and run_op.

A session's op marker (op_running / op_seq / op_started_at) is live while an op Job may
still be working on the session branch. A marker older than OP_STALE_SEC belongs to a
Job that died before clearing it; op Jobs get activeDeadlineSeconds below this, so no
Job outlives its marker.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import Any

OP_STALE_SEC = 1800.0
OP_JOB_DEADLINE_SEC = 1500  # Kubernetes kills the op Job before its marker goes stale
ALWAYS_PROTECTED = ("main", "master")  # never rewritten, whatever DEV_AGENT_PROD_BRANCHES says


def op_live(session: Any, now: float | None = None) -> bool:
    if not getattr(session, "op_running", None):
        return False
    started = getattr(session, "op_started_at", None) or 0.0
    return (time.time() if now is None else now) - started < OP_STALE_SEC


def op_note(session: Any) -> str:
    started = getattr(session, "op_started_at", None)
    when = (
        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)) if started else "an unknown time"
    )
    return f"{session.op_running} already running since {when} (op #{session.op_seq})"


def protected_branches(configured: Iterable[str]) -> frozenset[str]:
    """Casefolded names an op must never rewrite: configured prod branches plus main/master."""
    return frozenset(b.strip().casefold() for b in [*configured, *ALWAYS_PROTECTED] if b.strip())
