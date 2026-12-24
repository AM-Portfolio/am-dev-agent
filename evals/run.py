"""Run the cases through the dev API and link each trace to a Langfuse dataset run.

    python -m evals.run <run-name> [--cap 20]

Resumable: results are saved after each case. Nothing is pushed and no PR is opened.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from evals import cases as cases_mod
from evals.checks import check
from evals.clients import DailyLimit, DevAgent, Langfuse  # noqa: F401 - DailyLimit is part of run's interface

STATE_DIR = Path(__file__).parent / "results"
FINISHED = {"coding_done", "completed", "failed", "cancelled", "merged", "waiting_for_user"}
UNKNOWN_COST = 1.0  # assumed when a run reports none, so the cap still bites


def _wait(api, session_id: str, *, poll_sec: float, timeout_sec: float) -> dict:
    end = time.time() + timeout_sec
    while True:
        session = api.get(session_id)
        if session["status"] in FINISHED or session["status"] == "paused" or time.time() > end:
            return session
        time.sleep(poll_sec)


def _trace(lf, session: dict, *, poll_sec: float) -> dict | None:
    for _ in range(6):  # the trace is sent after the run ends
        trace = lf.trace_for(session)
        if trace:
            return trace
        time.sleep(poll_sec)
    return None


def run_cases(cases, run_name, api, lf, *, state_dir: Path = STATE_DIR, cap_usd: float = 20.0,
              poll_sec: float = 10.0, timeout_sec: float = 1800.0) -> str:
    """Returns "done", "pending" (run again to collect), "cap" or "daily-limit"."""
    mode = api.health().get("prMode")
    if mode != "stub":
        raise RuntimeError(f"the server's PR mode must be stub, not {mode!r}")
    state_dir.mkdir(parents=True, exist_ok=True)
    file = state_dir / f"{run_name}.json"
    state = json.loads(file.read_text(encoding="utf-8")) if file.is_file() else {}

    def save() -> None:
        file.write_text(json.dumps(state, indent=2), encoding="utf-8")

    for case in cases:
        entry = state.get(case.id) or {}
        if entry.get("status") == "done":
            continue
        if sum(e.get("costUsd", 0) for e in state.values()) >= cap_usd:
            return "cap"
        if not entry.get("sessionId") or entry.get("status") == "error":
            attempt = entry.get("attempt", 0) + 1
            try:
                sid = api.start({
                    "backend": "claude-code", "repo": case.repo, "task": case.task,
                    "phase": case.stage, "baseSha": case.base_sha, "noPush": True,
                    "slug": f"eval-{run_name}-{case.id}", "priority": 50,
                    "autonomy": "manual",  # no follow-up sessions the cap cannot see
                    "idempotency_key": f"eval-{run_name}-{case.id}-{attempt}",
                })
            except DailyLimit:
                return "daily-limit"
            # Reserved until the trace says what it really cost.
            entry = {"sessionId": sid, "status": "running", "attempt": attempt, "reserved": True,
                     "costUsd": entry.get("costUsd", 0) + UNKNOWN_COST}
            state[case.id] = entry
            save()
        session = _wait(api, entry["sessionId"], poll_sec=poll_sec, timeout_sec=timeout_sec)
        if session["status"] not in FINISHED:
            entry["status"] = "pending"  # still alive: the next run attaches to it again
            save()
            continue
        trace = _trace(lf, session, poll_sec=poll_sec)
        if trace is None:
            entry["status"] = "error"  # not judged: a limit, an outage, or no trace
            save()
            continue
        cost = (trace.get("metadata") or {}).get("costUsd")
        if cost is not None:
            entry["costUsd"] += cost - (UNKNOWN_COST if entry.pop("reserved", False) else 0)
        lf.link(run_name, f"dev-agent-{case.id}", trace["id"])
        for name, value in check(case, session, trace).items():
            lf.score(trace["id"], name, value)
        entry.update(status="done", traceId=trace["id"],
                     design=(session.get("result") or {}).get("design", ""))
        save()
    return "pending" if any(e["status"] == "pending" for e in state.values()) else "done"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_name")
    parser.add_argument("--cap", type=float, default=20.0)
    args = parser.parse_args()
    outcome = run_cases(cases_mod.load(), args.run_name, DevAgent(), Langfuse(), cap_usd=args.cap)
    print(f"{args.run_name}: {outcome}")


if __name__ == "__main__":
    main()
