"""Filesystem session store — survives process restart."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from am_dev_agent.adapters.session_policy.policy import (
    PendingPrompt,
    SessionPolicy,
    default_session_policy,
)
from am_dev_agent.shared.config import cache_dir, catalog_policy

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession


def _sessions_root() -> Path:
    return cache_dir() / "session-store"


def _session_path(root: Path, session_id: str) -> Path:
    safe = session_id.replace("/", "_").replace("\\", "_")
    return root / f"{safe}.json"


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
            "askedAt": data.get("asked_at", data.get("askedAt")),
            "timeoutSec": data.get("timeout_sec", data.get("timeoutSec")),
        }
    )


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
        result=data.get("result"),
        vendor_session_id=data.get("vendor_session_id"),
        pause_reason=data.get("pause_reason"),
        resume_count=int(data.get("resume_count") or 0),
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
        "result": session.result,
        "vendor_session_id": session.vendor_session_id,
        "pause_reason": session.pause_reason,
        "resume_count": session.resume_count,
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
    }


@dataclass
class FilesystemSessionStore:
    root: Path | None = None
    _cache: dict[str, CodingSession] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.root = Path(self.root) if self.root else _sessions_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self._load_all()

    def _load_all(self) -> None:
        assert self.root is not None
        for path in self.root.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                session = session_from_dict(data)
                self._cache[session.id] = session
            except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue

    def put(self, session: CodingSession) -> CodingSession:
        assert self.root is not None
        self._cache[session.id] = session
        path = _session_path(self.root, session.id)
        path.write_text(
            json.dumps(session_to_dict(session), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return session

    def get(self, session_id: str) -> CodingSession | None:
        if session_id in self._cache:
            return self._cache[session_id]
        assert self.root is not None
        path = _session_path(self.root, session_id)
        if not path.is_file():
            return None
        try:
            session = session_from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None
        self._cache[session.id] = session
        return session

    def list(self, *, limit: int = 50) -> list[CodingSession]:
        rows = sorted(
            self._cache.values(), key=lambda s: s.created_at, reverse=True
        )
        return rows[: max(1, min(limit, 200))]

    def new_id(self) -> str:
        return f"code-{uuid.uuid4().hex[:12]}"
