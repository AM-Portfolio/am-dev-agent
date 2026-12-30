"""Shared helpers for the session store contract tests (memory, fs and pg)."""

from __future__ import annotations

import threading
import time

import pytest

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.session_policy.policy import PendingPrompt

STORES = ["memory", "fs", "pg"]


def build_store(request, tmp_path):
    if request.param == "memory":
        from am_dev_agent.adapters.session_store.memory import MemorySessionStore

        return MemorySessionStore()
    if request.param == "fs":
        from am_dev_agent.adapters.session_store.filesystem import FilesystemSessionStore

        return FilesystemSessionStore(root=tmp_path / "sessions")
    pool = request.getfixturevalue("pg_pool_fixture")
    from am_dev_agent.adapters.session_store.pg import PgSessionStore
    from am_dev_agent.shared.migrate import migrate

    migrate(pool)
    return PgSessionStore(pool)


def make_session(sid: str, *, status: str = "running", created_at: float | None = None,
                 **kw) -> CodingSession:
    now = created_at if created_at is not None else time.time()
    return CodingSession(
        id=sid, backend="codex", task="do it", status=status, requester="t",
        created_at=now, updated_at=now, repo="am-x", **kw,
    )


def rich_session(sid: str) -> CodingSession:
    s = make_session(sid, status="waiting_for_user")
    s.logs = ["a", "b"]
    s.result = {"kind": "plan", "n": [1, 2]}
    s.changed_files = ["x.py"]
    s.flags = ["f1"]
    s.vendor_session_id = "v-1"
    s.resume_count = 2
    s.stage = "implement"
    s.started_at, s.finished_at, s.pr_opened_at = 1_700_000_000.5, 1_700_000_009.5, 1_700_000_010.5
    s.verdict, s.failure_codes = "failed", ["no_tests"]
    s.cost_usd, s.turns, s.duration_ms = 0.25, 4, 9000
    s.cost_partial = s.follow_up = s.rerun_asked = True
    s.source = "api"
    s.op_running = "rebase"
    s.op_seq = 3
    s.op_started_at = 1_700_000_001.25
    s.op_result = {"op": "rebase", "status": "rebase_conflict", "files": ["a.py"]}
    s.session_policy.phase = "review"
    s.session_policy.suggested_skills = ["s1"]
    s.pending_prompt = PendingPrompt(
        question="pick?", options=["a", "b"], recommended="a", phase="review",
        skill="s1", asked_at=1_700_000_000.5, timeout_sec=60,
    )
    return s


def run_together(*fns, timeout: float = 10.0) -> list:
    """Start each fn in its own thread behind a barrier; return results (or raise)."""
    barrier = threading.Barrier(len(fns), timeout=timeout)
    results: list = [None] * len(fns)
    errors: list[BaseException] = []

    def wrap(i, fn):
        try:
            barrier.wait()
            results[i] = fn()
        except BaseException as exc:  # noqa: BLE001 - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=wrap, args=(i, fn)) for i, fn in enumerate(fns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout)
        if t.is_alive():
            pytest.fail("thread did not finish")
    if errors:
        raise errors[0]
    return results
