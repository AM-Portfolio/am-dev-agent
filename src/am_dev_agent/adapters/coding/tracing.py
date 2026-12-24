"""One Langfuse trace per session, sent when the run is over.

Off unless LANGFUSE_HOST, LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set.
Tool inputs are masked and cut; file contents and command output are never sent.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

import requests

from am_dev_agent.adapters.coding.skill_gate import has_skill
from am_dev_agent.adapters.coding.stream_detail import mask
from am_dev_agent.adapters.session_policy.required_skills import (
    gate_enabled,
    required_for,
    rule_names,
)
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("tracing")
_INPUT_KEYS = ("skill", "file_path", "command", "pattern", "path", "description", "url")
_CUT = 500
_TASK_CUT = 20_000  # the whole prompt, so a scored result can be explained
_MAX_STEPS = 500
_lock = threading.Lock()
_runs: dict[str, dict[str, Any]] = {}


def _config() -> tuple[str, str, str] | None:
    values = tuple(os.environ.get(f"LANGFUSE_{n}", "").strip()
                   for n in ("HOST", "PUBLIC_KEY", "SECRET_KEY"))
    return values if all(values) else None  # type: ignore[return-value]


def without_keys(env: dict[str, str]) -> dict[str, str]:
    """The agent's CLI must not be able to read or write traces."""
    return {k: v for k, v in env.items() if not k.upper().startswith("LANGFUSE_")}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean(text: Any) -> str:
    # Cut before masking too: masking a very long unbroken input is slow.
    return mask(str(text)[: _CUT * 8])[:_CUT]


def _task(text: str) -> str:
    # Mask a little past the cut, so a secret on the boundary is not left half visible.
    return mask(text[: _TASK_CUT + 500])[:_TASK_CUT]


def _command(text: Any) -> str:
    """First line only: what follows it is often a file's content (heredoc, multi-line echo)."""
    first, _, rest = str(text).partition("\n")
    first, here, _ = first.partition("<<<")
    writer = re.search(r"\b(echo|printf)\b", first)
    if writer and re.search(r"(?<!-)>(?!&)|\|\s*tee\b", first):
        return f"{writer.group(1)} … (content not sent)"
    return _clean(first) + (" (rest not sent)" if rest or here else "")


def stage_result(session: Any, work_store: Any) -> bool | None:
    """Pass or fail only when this run was the one judged. Never raises."""
    if work_store is None or not session.work_id or session.status in {"cancelled", "paused"}:
        return None
    try:
        item = work_store.get(session.work_id)
        stage = (session.session_policy.phase or "").strip().lower()
        state = item.stages.get(stage) if item is not None else None
        if state is None or session.id not in state.session_ids:
            return None
        return {"passed": True, "failed": False}.get(state.status)
    except Exception as exc:  # noqa: BLE001 - tracing must never break a run
        log.warning("stage not read session_id=%s: %s", session.id, type(exc).__name__)
        return None


def observe(session_id: str, line: str) -> None:
    """Collect one stream-json line."""
    if _config() is None:
        return
    try:
        obj = json.loads(line)
        kind = obj.get("type")
        blocks = (obj.get("message") or {}).get("content") if kind != "result" else []
    except (ValueError, AttributeError):
        return
    with _lock:
        run = _runs.setdefault(session_id, {"steps": {}, "result": {}, "blocks": 0})
        if kind == "result":
            run["result"] = obj
        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and len(run["steps"]) < _MAX_STEPS:
                inputs = block.get("input") if isinstance(block.get("input"), dict) else {}
                run["steps"][str(block.get("id"))] = {
                    "name": str(block.get("name") or "tool"),
                    "input": {k: (_command if k == "command" else _clean)(inputs[k])
                              for k in _INPUT_KEYS if inputs.get(k)},
                    "startTime": _now(), "endTime": None, "level": "DEFAULT",
                }
            elif block.get("type") == "tool_result":
                step = run["steps"].get(str(block.get("tool_use_id")))
                if step is not None:
                    step["endTime"] = _now()
                    step["level"] = "ERROR" if block.get("is_error") else "DEFAULT"
                if block.get("is_error") and "Blocked: first load" in str(block.get("content")):
                    run["blocks"] += 1


def _batch(session: Any, run: dict[str, Any], stage_passed: bool | None) -> list[dict[str, Any]]:
    trace_id = f"{session.id}-{uuid.uuid4().hex[:8]}"  # a resumed session gets its own trace
    phase = (session.session_policy.phase or "session").strip().lower()
    required = required_for(phase, session.task) if gate_enabled() else []
    loaded = list(session.loaded_skills)
    missed = [s for s in required if not has_skill(loaded, s)]
    result = run["result"]
    usage = result.get("usage") or {}

    def event(kind: str, body: dict[str, Any]) -> dict[str, Any]:
        return {"id": uuid.uuid4().hex, "type": kind, "timestamp": _now(), "body": body}

    events = [event("trace-create", {
        "id": trace_id,
        "name": f"dev-agent {phase}",
        "sessionId": session.work_id or session.id,
        "userId": session.requester,
        "input": _task(session.task.split("\n\nStage requirements (", 1)[0]),
        "output": _clean(session.work_summary or session.error or ""),
        "tags": [t for t in (session.backend, session.repo, phase) if t],
        "metadata": {
            "devAgentSession": session.id, "repo": session.repo, "status": session.status,
            "devAgentCommit": os.environ.get("DEV_AGENT_COMMIT", ""), "baseSha": session.base_sha or "",
            "error": _clean(session.error or ""), "skillsRequired": required,
            "skillsLoaded": loaded, "skillsUsed": list(session.used_skills or []),
            "skillsMissed": missed, "rules": rule_names(dict(os.environ)),
            "decisions": [
                {**d, **{k: _clean(d.get(k, "")) for k in ("question", "pick", "reason")},
                 "options": [_clean(o) for o in d.get("options", [])]}
                for d in session.decisions
            ],
            "gateBlocks": run["blocks"], "turns": result.get("num_turns"),
            "costUsd": result.get("total_cost_usd"), "durationMs": result.get("duration_ms"),
        },
    })]
    for step in run["steps"].values():
        events.append(event("span-create", {
            **step, "id": uuid.uuid4().hex, "traceId": trace_id,
            "endTime": step["endTime"] or step["startTime"],
        }))
    if usage:
        events.append(event("generation-create", {
            "id": uuid.uuid4().hex, "traceId": trace_id, "name": "claude usage",
            "usage": {"input": usage.get("input_tokens") or 0,
                      "output": usage.get("output_tokens") or 0},
        }))
    scores = {"required_skills_loaded": None if not required else int(not missed),
              "stage_passed": None if stage_passed is None else int(stage_passed)}
    for name, value in scores.items():
        if value is not None:
            events.append(event("score-create", {
                "id": uuid.uuid4().hex, "traceId": trace_id, "name": name, "value": value}))
    return events


def send(session: Any, *, stage_passed: bool | None) -> None:
    """Send and forget what was collected. Never raises."""
    with _lock:
        run = _runs.pop(session.id, None)
    config = _config()
    if config is None:
        return
    host, public, secret = config
    try:
        reply = requests.post(
            f"{host.rstrip('/')}/api/public/ingestion",
            json={"batch": _batch(session, run or {"steps": {}, "result": {}, "blocks": 0},
                                  stage_passed)},
            auth=(public, secret), timeout=10,
        )
        errors = reply.json().get("errors") if reply.status_code < 300 else None
        if reply.status_code >= 300 or errors:
            log.warning("trace rejected session_id=%s status=%s errors=%s",
                        session.id, reply.status_code, len(errors or []))
    except Exception as exc:  # noqa: BLE001 - tracing must never break a run
        log.warning("trace not sent session_id=%s: %s", session.id, type(exc).__name__)
