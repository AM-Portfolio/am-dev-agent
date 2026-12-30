"""Coordination slice — lease occupancy + overlap check."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from am_dev_agent.adapters.change_tracker.overlap import classify_overlap
from am_dev_agent.adapters.change_tracker.tracker import ChangeSet
from am_dev_agent.adapters.git_worktree.retention import reclaim_idle_worktrees
from am_dev_agent.adapters.workflows.runner import run_check_command
from am_dev_agent.shared.auth import UserContext, require_admin, require_mutate, require_read
from am_dev_agent.shared.deps import AppDeps
from am_dev_agent.shared.errors import NotFoundError

router = APIRouter(tags=["coordination"])


def _deps(request: Request) -> AppDeps:
    return request.app.state.deps


class OverlapBody(BaseModel):
    session_a: str = Field(..., min_length=1)
    session_b: str = Field(..., min_length=1)


@router.get("/api/v1/dev-agent/coordination/leases")
def list_leases(
    request: Request,
    repo: str | None = None,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    lease = _deps(request).coding.lease
    rows = lease.occupants(repo) if repo else lease.all_occupants()
    return {
        "items": [
            {
                "repo": r.repo,
                "sessionId": r.session_id,
                "acquiredAt": r.acquired_at,
            }
            for r in rows
        ]
    }


@router.post("/api/v1/dev-agent/coordination/overlap")
def check_overlap(
    body: OverlapBody,
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    coding = _deps(request).coding
    merge = _deps(request).merge
    a = coding.get_session(body.session_a)
    b = coding.get_session(body.session_b)
    if a is None or b is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
    merge.refresh_changes(a)
    merge.refresh_changes(b)
    kind = classify_overlap(
        ChangeSet(files=a.changed_files, symbols=a.touched_symbols, contracts=a.touched_contracts),
        ChangeSet(files=b.changed_files, symbols=b.touched_symbols, contracts=b.touched_contracts),
    )
    return {
        "overlap": kind.value,
        "sessionA": a.id,
        "sessionB": b.id,
        "changedFilesA": a.changed_files,
        "changedFilesB": b.changed_files,
        "symbolsA": a.touched_symbols,
        "symbolsB": b.touched_symbols,
        "contractsA": a.touched_contracts,
        "contractsB": b.touched_contracts,
    }


@router.post("/api/v1/dev-agent/sessions/{session_id}/refresh-changes")
def refresh_changes(
    session_id: str,
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    merge = _deps(request).merge
    session = _deps(request).coding.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
    merge.refresh_changes(session)
    return {"item": session.to_dict()}


@router.post("/api/v1/dev-agent/coordination/reclaim-worktrees")
def reclaim_worktrees(
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    coding = _deps(request).coding
    removed = reclaim_idle_worktrees(store=coding.store, worktrees=coding.worktrees)
    return {"removed": removed, "count": len(removed)}


class ReviewCompleteBody(BaseModel):
    required_check_command: str | None = None


@router.post("/api/v1/dev-agent/sessions/{session_id}/review-complete")
def mark_review_complete(
    session_id: str,
    request: Request,
    body: ReviewCompleteBody | None = None,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    cmd = (body.required_check_command if body else None) or None
    if cmd:
        require_admin(_user)  # it runs in a shell in this pod
    coding = _deps(request).coding
    session = coding.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
    if cmd:
        result = run_check_command(cmd, cwd=session.worktree_path)
        if not result.ok:
            if "checks_failed" not in session.flags:
                session.flags.append("checks_failed")
            session.status = "checks_failed"
            session.logs.append(f"requiredChecks failed: {result.output[-200:]}")
            coding.store.put(session)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="requiredChecks failed",
            )
        session.flags = [f for f in session.flags if f != "checks_failed"]
        session.logs.append("requiredChecks passed")
    if "review_complete" not in session.flags:
        session.flags.append("review_complete")
    session.session_policy.phase = "review"
    session.logs.append("review_complete")
    coding.store.put(session)
    return {"item": session.to_dict()}
