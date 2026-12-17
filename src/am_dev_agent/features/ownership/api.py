"""Live repository ownership view."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request

from am_dev_agent.adapters.change_tracker.overlap import classify_overlap
from am_dev_agent.adapters.change_tracker.tracker import ChangeSet
from am_dev_agent.shared.auth import UserContext, require_read
from am_dev_agent.shared.deps import AppDeps

router = APIRouter(tags=["ownership"])


def _deps(request: Request) -> AppDeps:
    return request.app.state.deps


@router.get("/api/v1/dev-agent/ownership")
def ownership(
    request: Request,
    repo: str | None = None,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    deps = _deps(request)
    sessions = deps.coding.list_sessions(limit=200)
    if repo:
        sessions = [s for s in sessions if s.repo == repo]

    items: list[dict[str, Any]] = []
    for s in sessions:
        deps.merge.refresh_changes(s)
        items.append(
            {
                "sessionId": s.id,
                "repo": s.repo,
                "backend": s.backend,
                "status": s.status,
                "mergeState": s.merge_state,
                "branch": s.branch,
                "worktreePath": s.worktree_path,
                "baseSha": s.base_sha,
                "changedFiles": s.changed_files,
                "touchedSymbols": s.touched_symbols,
                "touchedContracts": s.touched_contracts,
                "flags": s.flags,
                "prUrl": s.pr_url,
                "peerBlockers": s.peer_blockers,
                "task": s.task,
                "pendingPrompt": (
                    s.pending_prompt.to_dict() if s.pending_prompt else None
                ),
                "phase": s.session_policy.phase,
                "suggestedSkills": list(s.session_policy.suggested_skills),
            }
        )

    edges: list[dict[str, Any]] = []
    for i, a in enumerate(sessions):
        for b in sessions[i + 1 :]:
            if not a.repo or a.repo != b.repo:
                continue
            kind = classify_overlap(
                ChangeSet(
                    files=a.changed_files,
                    symbols=a.touched_symbols,
                    contracts=a.touched_contracts,
                ),
                ChangeSet(
                    files=b.changed_files,
                    symbols=b.touched_symbols,
                    contracts=b.touched_contracts,
                ),
            )
            if kind.value == "independent":
                continue
            edges.append(
                {
                    "a": a.id,
                    "b": b.id,
                    "repo": a.repo,
                    "overlap": kind.value,
                }
            )

    return {
        "items": items,
        "conflictEdges": edges,
        "temporalRuns": deps.coding.temporal.list_runs()[-20:],
        "queue": deps.coding.spawn_queue.stats(),
        "admittedBySource": deps.intake.source_counts(),
        "policy": {
            "multipleSessionsPerRepo": True,
            "sharedWorkingDirectory": False,
            "mergeAuthority": "human-only",
            "ingress": ["api", "webhook", "temporal", "mcp"],
        },
    }
