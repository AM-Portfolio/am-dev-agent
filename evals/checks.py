"""Exact checks on one run: no model involved."""

from __future__ import annotations

from typing import Any

_EDITS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}


def _is_code(path: str) -> bool:
    path = "/" + path.replace("\\", "/").lstrip("/")
    return not any(part in path for part in ("/docs/", "/tmp/", "/.claude/"))


def check(case: Any, session: dict[str, Any], trace: dict[str, Any]) -> dict[str, int]:
    meta = trace.get("metadata") or {}
    result = session.get("result") or {}
    edited = [str((o.get("input") or {}).get("file_path") or "")
              for o in trace.get("observations") or []
              if o.get("name") in _EDITS and o.get("level") != "ERROR"]  # refused: no change
    edited += list(session.get("changedFiles") or [])
    out = {
        "stage_ok": int((trace.get("scores") or {}).get("stage_passed") == 1),
        "required_skills_ok": int(not meta.get("skillsMissed")),
        "within_limits": int((meta.get("turns") or 0) <= case.expect.get("maxTurns", 60)
                             and (meta.get("costUsd") or 0) <= case.expect.get("maxCostUsd", 1.0)),
    }
    if case.stage == "plan":
        out["plan_files"] = int(bool((result.get("plan") or {}).get("files")) and bool(result.get("design")))
        out["no_code_changed"] = int(not any(p and _is_code(p) for p in edited))
    return out
