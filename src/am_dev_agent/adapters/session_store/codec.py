"""CodingSession <-> plain dict (snake_case), shared by the fs and pg stores."""

from __future__ import annotations

import time
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from am_dev_agent.adapters.session_policy.policy import (
    PendingPrompt,
    SessionPolicy,
    default_session_policy,
)
from am_dev_agent.shared.config import catalog_policy

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession


def _policy_from_dict(data: dict[str, Any] | None) -> SessionPolicy:
    if not data:
        return default_session_policy()
    # Accept both snake_case (disk) and API camelCase.
    timeout = data.get("wait_timeout_sec", data.get("waitTimeoutSec", 1800))
    policy = default_session_policy(
        autonomy=str(data.get("autonomy") or "recommend"),
        phase=str(data.get("phase") or "implement"),
        wait_timeout_sec=int(timeout or 1800),
        gates={str(k): str(v) for k, v in (data.get("gates") or {}).items()},
        skills={k: list(v) for k, v in (data.get("skills") or {}).items()},
    )
    policy.suggested_skills = list(
        data.get("suggested_skills") or data.get("suggestedSkills") or []
    )
    policy.unavailable_skills = list(
        data.get("unavailable_skills") or data.get("unavailableSkills") or []
    )
    policy.skill_instruction = str(
        data.get("skill_instruction") or data.get("skillInstruction") or ""
    )
    return policy


def _pending_from_dict(data: dict[str, Any] | None) -> PendingPrompt | None:
    if not data:
        return None
    return PendingPrompt.from_dict(
        {
            "question": data.get("question"),
            "options": data.get("options"),
            "recommended": data.get("recommended"),
            "phase": data.get("phase"),
            "skill": data.get("skill"),
            "reason": data.get("reason"),
            "askedAt": data.get("asked_at", data.get("askedAt")),
            "timeoutSec": data.get("timeout_sec", data.get("timeoutSec")),
        }
    )


def _optional(data: dict[str, Any], key: str, kind: type) -> Any:
    return kind(data[key]) if data.get(key) is not None else None


def session_from_dict(data: dict[str, Any]) -> CodingSession:
    from am_dev_agent.adapters.coding.base import CodingSession

    return CodingSession(
        id=str(data["id"]),
        backend=str(data["backend"]),
        task=str(data["task"]),
        status=str(data["status"]),
        requester=str(data.get("requester") or ""),
        created_at=float(data.get("created_at") or time.time()),
        updated_at=float(data.get("updated_at") or time.time()),
        repo=data.get("repo"),
        logs=list(data.get("logs") or []),
        error=data.get("error"),
        available=bool(data.get("available", True)),
        policy=dict(data.get("policy") or catalog_policy()),
        worktree_path=data.get("worktree_path"),
        repo_root=data.get("repo_root"),
        branch=data.get("branch"),
        base_sha=data.get("base_sha"),
        changed_files=list(data.get("changed_files") or []),
        touched_symbols=list(data.get("touched_symbols") or []),
        touched_contracts=list(data.get("touched_contracts") or []),
        flags=list(data.get("flags") or []),
        merge_state=data.get("merge_state"),
        pr_url=data.get("pr_url"),
        peer_blockers=list(data.get("peer_blockers") or []),
        context_seed=data.get("context_seed"),
        cache_hits=list(data.get("cache_hits") or []),
        session_policy=_policy_from_dict(data.get("session_policy")),
        pending_prompt=_pending_from_dict(data.get("pending_prompt")),
        last_answer=data.get("last_answer"),
        slug=data.get("slug"),
        start_commit=data.get("start_commit"),
        no_push=bool(data.get("no_push")),
        result=data.get("result"),
        vendor_session_id=data.get("vendor_session_id"),
        pause_reason=data.get("pause_reason"),
        resume_count=int(data.get("resume_count") or 0),
        priority=int(data.get("priority") or 0),
        worker_id=data.get("worker_id"),
        op_running=data.get("op_running"),
        op_seq=int(data.get("op_seq") or 0),
        op_started_at=(
            float(data["op_started_at"]) if data.get("op_started_at") is not None else None
        ),
        op_result=data.get("op_result"),
        work_id=data.get("work_id"),
        docs_only=bool(data.get(
            "docs_only",
            (data.get("session_policy") or {}).get("phase") in {"plan", "analysis", "review"}
        )),
        used_skills=(
            list(data["used_skills"]) if data.get("used_skills") is not None else None
        ),
        loaded_skills=list(data.get("loaded_skills") or []),
        diff_stats=dict(data.get("diff_stats") or {}),
        work_summary=str(data.get("work_summary") or ""),
        decisions=list(data.get("decisions") or []),
        stage=data.get("stage"),
        started_at=_optional(data, "started_at", float),
        finished_at=_optional(data, "finished_at", float),
        verdict=str(data.get("verdict") or "not_judged"),
        failure_codes=list(data.get("failure_codes") or []),
        cost_usd=_optional(data, "cost_usd", float),
        turns=_optional(data, "turns", int),
        duration_ms=_optional(data, "duration_ms", int),
        cost_partial=bool(data.get("cost_partial")),
        source=data.get("source"),
        follow_up=bool(data.get("follow_up")),
        rerun_asked=bool(data.get("rerun_asked")),
        pr_opened_at=_optional(data, "pr_opened_at", float),
        version=int(data.get("version") or 0),
    )


def session_to_dict(session: CodingSession) -> dict[str, Any]:
    pending = None
    if session.pending_prompt is not None:
        pending = asdict(session.pending_prompt)
    sp = session.session_policy
    return {
        "id": session.id,
        "backend": session.backend,
        "task": session.task,
        "status": session.status,
        "requester": session.requester,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "repo": session.repo,
        "logs": list(session.logs),
        "error": session.error,
        "available": session.available,
        "policy": dict(session.policy),
        "worktree_path": session.worktree_path,
        "repo_root": session.repo_root,
        "branch": session.branch,
        "slug": session.slug,
        "start_commit": session.start_commit,
        "no_push": session.no_push,
        "result": session.result,
        "vendor_session_id": session.vendor_session_id,
        "pause_reason": session.pause_reason,
        "resume_count": session.resume_count,
        "priority": session.priority,
        "worker_id": session.worker_id,
        "op_running": session.op_running,
        "op_seq": session.op_seq,
        "op_started_at": session.op_started_at,
        "op_result": session.op_result,
        "base_sha": session.base_sha,
        "changed_files": list(session.changed_files),
        "touched_symbols": list(session.touched_symbols),
        "touched_contracts": list(session.touched_contracts),
        "flags": list(session.flags),
        "merge_state": session.merge_state,
        "pr_url": session.pr_url,
        "peer_blockers": list(session.peer_blockers),
        "context_seed": session.context_seed,
        "cache_hits": list(session.cache_hits),
        "session_policy": {
            "autonomy": sp.autonomy,
            "phase": sp.phase,
            "wait_timeout_sec": sp.wait_timeout_sec,
            "gates": dict(sp.gates),
            "skills": {k: list(v) for k, v in sp.skills.items()},
            "suggested_skills": list(sp.suggested_skills),
            "unavailable_skills": list(sp.unavailable_skills),
            "skill_instruction": sp.skill_instruction,
        },
        "pending_prompt": pending,
        "last_answer": session.last_answer,
        "work_id": session.work_id,
        "docs_only": session.docs_only,
        "used_skills": None if session.used_skills is None else list(session.used_skills),
        "loaded_skills": list(session.loaded_skills),
        "diff_stats": dict(session.diff_stats),
        "work_summary": session.work_summary,
        "decisions": list(session.decisions),
        "stage": session.stage,
        "started_at": session.started_at,
        "finished_at": session.finished_at,
        "verdict": session.verdict,
        "failure_codes": list(session.failure_codes),
        "cost_usd": session.cost_usd,
        "turns": session.turns,
        "duration_ms": session.duration_ms,
        "cost_partial": session.cost_partial,
        "source": session.source,
        "follow_up": session.follow_up,
        "rerun_asked": session.rerun_asked,
        "pr_opened_at": session.pr_opened_at,
        "version": session.version,
    }
