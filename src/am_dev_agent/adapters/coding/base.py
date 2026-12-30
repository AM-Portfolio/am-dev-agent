"""Coding session types + local start helper (adapter edge)."""

from __future__ import annotations

import shutil
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from am_dev_agent.adapters.session_policy.policy import (
    PendingPrompt,
    SessionPolicy,
    default_session_policy,
)
from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.shared.config import catalog_policy, coding_dry_run, hub_sse_url


@dataclass(slots=True)
class CodingSession:
    id: str
    backend: str
    task: str
    status: str
    requester: str
    created_at: float
    updated_at: float
    repo: str | None = None
    logs: list[str] = field(default_factory=list)
    error: str | None = None
    available: bool = True
    policy: dict[str, Any] = field(default_factory=catalog_policy)
    worktree_path: str | None = None
    repo_root: str | None = None
    branch: str | None = None
    base_sha: str | None = None
    changed_files: list[str] = field(default_factory=list)
    touched_symbols: list[str] = field(default_factory=list)
    touched_contracts: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    merge_state: str | None = None
    pr_url: str | None = None
    peer_blockers: list[str] = field(default_factory=list)
    context_seed: str | None = None
    cache_hits: list[str] = field(default_factory=list)
    session_policy: SessionPolicy = field(default_factory=default_session_policy)
    pending_prompt: PendingPrompt | None = None
    last_answer: str | None = None
    slug: str | None = None
    start_commit: str | None = None  # pinned by the caller; the branch starts here
    no_push: bool = False  # eval runs: the branch never leaves the worker
    result: dict[str, Any] | None = None
    vendor_session_id: str | None = None  # CLI's own session id (native resume)
    pause_reason: str | None = None  # limit_hit | worker_lost while status == paused
    resume_count: int = 0
    priority: int = 0  # queue priority given at start; every re-admit reuses it
    worker_id: str | None = None  # lease owner of the current run (its Job name, remote)
    # One-shot op (remote rebase): the running op's name, its attempt number (also in
    # the op Job name), when it was launched, and the last op's outcome.
    op_running: str | None = None
    op_seq: int = 0
    op_started_at: float | None = None
    op_result: dict[str, Any] | None = None
    work_id: str | None = None
    docs_only: bool = False  # no approved design: commit and push only docs/
    used_skills: list[str] | None = None  # None: not recorded (no stream to read)
    loaded_skills: list[str] = field(default_factory=list)  # proven by a result
    diff_stats: dict[str, Any] = field(default_factory=dict)
    work_summary: str = ""
    decisions: list[dict[str, Any]] = field(default_factory=list)  # one per answered question
    stage: str | None = None
    started_at: float | None = None  # first CLI start
    finished_at: float | None = None  # stamped once by the store (patching.stamp_finished)
    verdict: str = "not_judged"
    failure_codes: list[str] = field(default_factory=list)
    cost_usd: float | None = None
    turns: int | None = None
    duration_ms: int | None = None
    cost_partial: bool = False
    source: str | None = None  # None: a row written before run metrics
    follow_up: bool = False
    rerun_asked: bool = False
    pr_opened_at: float | None = None
    version: int = 0  # bumped by the store on every write (optimistic concurrency)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "backend": self.backend,
            "task": self.task,
            "status": self.status,
            "requester": self.requester,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "repo": self.repo,
            "error": self.error,
            "available": self.available,
            "policy": {
                **self.policy,
                "interaction": self.session_policy.to_dict(),
            },
            "logCount": len(self.logs),
            "worktreePath": self.worktree_path,
            "repoRoot": self.repo_root,
            "branch": self.branch,
            "slug": self.slug,
            "result": self.result,
            "pauseReason": self.pause_reason,
            "resumeCount": self.resume_count,
            "priority": self.priority,
            "workerId": self.worker_id,
            "opRunning": self.op_running,
            "opSeq": self.op_seq,
            "opStartedAt": self.op_started_at,
            "opResult": self.op_result,
            "vendorSessionId": self.vendor_session_id,
            "baseSha": self.base_sha,
            "changedFiles": list(self.changed_files),
            "touchedSymbols": list(self.touched_symbols),
            "touchedContracts": list(self.touched_contracts),
            "flags": list(self.flags),
            "mergeState": self.merge_state,
            "prUrl": self.pr_url,
            "peerBlockers": list(self.peer_blockers),
            "contextSeed": self.context_seed,
            "cacheHits": list(self.cache_hits),
            "pendingPrompt": (
                self.pending_prompt.to_dict() if self.pending_prompt else None
            ),
            "lastAnswer": self.last_answer,
            "phase": self.session_policy.phase,
            "suggestedSkills": list(self.session_policy.suggested_skills),
            "workId": self.work_id,
            "usedSkills": self.used_skills,
            "diffStats": self.diff_stats,
            "workSummary": self.work_summary,
            "decisions": list(self.decisions),
            "stage": self.stage,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "verdict": self.verdict,
            "failureCodes": list(self.failure_codes),
            "costUsd": self.cost_usd,
            "costPartial": self.cost_partial,
            "turns": self.turns,
            "durationMs": self.duration_ms,
        }


class CodingBackendAdapter(Protocol):
    backend_id: str
    title: str
    kind: str

    def probe(self) -> dict[str, Any]: ...

    def start(
        self,
        *,
        task: str,
        requester: str,
        repo: str | None = None,
        store: MemorySessionStore,
        session_id: str | None = None,
        **facts: Any,  # stage, source, follow_up, rerun_asked: see start_local_session
    ) -> CodingSession: ...


def which_any(*names: str) -> str | None:
    for name in names:
        path = shutil.which(name)
        if path:
            return path
    return None


def start_local_session(
    *,
    backend_id: str,
    task: str,
    requester: str,
    repo: str | None,
    store: MemorySessionStore,
    available: bool,
    probe_note: str,
    session_id: str | None = None,
    stage: str | None = None,
    source: str | None = None,
    follow_up: bool = False,
    rerun_asked: bool = False,
) -> CodingSession:
    now = time.time()
    if not available:
        status = "unavailable"
        logs = [
            probe_note,
            "CLI/service not found — install or set DEV_AGENT_*_BIN / *_URL / *_LOCAL.",
        ]
    elif coding_dry_run():
        status = "running"
        logs = [
            probe_note,
            "DEV_AGENT_CODING_DRY_RUN=1 — local dry session (no subprocess).",
            f"Hub-only MCP: {hub_sse_url() or 'disabled in this env'}",
            "Catalog: skills+rules only; secrets via Vault/Hub paths.",
            f"Task: {task}",
        ]
    else:
        status = "queued"
        logs = [
            probe_note,
            "Dry-run off — session queued for local spawn (operator).",
            f"Hub-only MCP: {hub_sse_url() or 'disabled in this env'}",
            f"Task: {task}",
        ]
    session = CodingSession(
        id=session_id or store.new_id(),
        backend=backend_id,
        task=task,
        status=status,
        requester=requester,
        created_at=now,
        updated_at=now,
        repo=repo,
        logs=logs,
        available=available,
        error=None if available else "backend_unavailable",
        stage=stage,
        source=source,
        follow_up=follow_up,
        rerun_asked=rerun_asked,
    )
    return store.put(session)
