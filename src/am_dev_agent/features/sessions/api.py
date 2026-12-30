"""Sessions slice API."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from am_dev_agent.adapters.coding.runtime import get_live_events
from am_dev_agent.features.sessions import service
from am_dev_agent.features.sessions.sse import sse_frames
from am_dev_agent.features.sessions.models import (
    AnswerBody,
    StartCodingSessionBody,
    SubmitAskBody,
)
from am_dev_agent.shared.auth import (
    UserContext,
    caller_identity,
    is_approver,
    require_approve,
    require_mutate,
    require_read,
    require_user,
)
from am_dev_agent.shared.config import sse_idle_sec, sse_keepalive_sec
from am_dev_agent.shared.deps import AppDeps
from am_dev_agent.shared.errors import (
    BadRequestError,
    ConflictError,
    GuardrailBlockedError,
    NotFoundError,
)
from am_dev_agent.shared.logging_setup import get_logger

router = APIRouter(tags=["sessions"])
log = get_logger("sessions.api")


class RecordFindingBody(BaseModel):
    kind: str = Field(
        description="search | gitnexus | analysis | chat_memory"
    )
    body: str
    query: str | None = None
    meta: dict[str, Any] | None = None


_DESIGN_NEEDS_APPROVER = "A design needs an approver: sign in to Jarvis to approve it."


def _deps(request: Request) -> AppDeps:
    return request.app.state.deps


@router.get("/api/v1/dev-agent/sessions")
def list_sessions(
    request: Request,
    limit: int = 50,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    items = [
        s.to_dict()
        for s in service.list_sessions(_deps(request).coding, limit=limit)
    ]
    return {"items": items, "userId": _user.user_id}


@router.post("/api/v1/dev-agent/sessions")
def start_session(
    body: StartCodingSessionBody,
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    from am_dev_agent.adapters.intake.models import WorkRequest

    idem = request.headers.get("Idempotency-Key")
    req = WorkRequest(
        source="api",
        backend=body.backend.strip(),
        task=body.task,
        requester=_user.user_id,
        repo=body.repo,
        host_launchers=body.host_launchers,
        autonomy=body.autonomy,
        phase=body.phase,
        wait_timeout_sec=body.wait_timeout_sec,
        gates=body.gates,
        skills=body.skills,
        slug=body.slug,
        base_commit=body.baseSha,
        no_push=body.noPush,
        priority=body.priority if body.priority is not None else 50,
        idempotency_key=(idem or "").strip() or None,
        approver=is_approver(_user),
    )
    try:
        result = _deps(request).intake.accept(req)
    except GuardrailBlockedError as exc:
        log.warning("start_session blocked by guardrails: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
        ) from exc
    except NotFoundError as exc:
        log.warning("start_session not found: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except BadRequestError as exc:
        log.warning("start_session bad request: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    log.info(
        "start_session session_id=%s reused=%s backend=%s phase=%s",
        result.session_id,
        result.reused,
        body.backend.strip(),
        body.phase or "-",
    )
    return {
        "item": result.item,
        "sessionId": result.session_id,
        "reused": result.reused,
        "queue": result.queue,
        "source": "api",
        "userId": _user.user_id,
    }


@router.get("/api/v1/dev-agent/sessions/{session_id}")
def get_session(
    session_id: str,
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    try:
        session = service.get(_deps(request).coding, session_id)
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    return {"item": session.to_dict(), "userId": _user.user_id}


@router.get("/api/v1/dev-agent/sessions/{session_id}/result")
def get_session_result(
    session_id: str,
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    """Plan / review result envelope (null until the session reports or exits)."""
    try:
        session = service.get(_deps(request).coding, session_id)
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    log.info(
        "get_result session_id=%s has_result=%s", session_id, session.result is not None
    )
    return {"result": session.result, "sessionId": session.id, "userId": _user.user_id}


@router.post("/api/v1/dev-agent/sessions/{session_id}/cancel")
def cancel_session(
    session_id: str,
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    try:
        session = service.cancel(_deps(request).coding, session_id)
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except ConflictError as exc:
        log.warning("session write conflict session_id=%s: %s", session_id, exc)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    log.info("cancel_session session_id=%s status=%s", session_id, session.status)
    return {"item": session.to_dict(), "userId": _user.user_id}


@router.post("/api/v1/dev-agent/sessions/{session_id}/approve")
def approve_session(
    session_id: str,
    request: Request,
    _user: UserContext = Depends(require_user),
) -> dict[str, Any]:
    """Approve an awaiting_approval session so it is queued/launched.

    A waiting design needs an approver role; any other paused session, a mutate role.
    """
    coding = _deps(request).coding
    try:
        current = coding.get_session(session_id)
        if current is not None and coding.awaiting_design(current) is not None:
            require_approve(_user)
            item = coding.approve_work_plan(current, by=caller_identity(_user))
            return {"item": current.to_dict(), "workId": item.id, "approvedBy": _user.user_id}
        require_mutate(_user)
        session = coding.resume_session(session_id)
    except GuardrailBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
        ) from exc
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except BadRequestError as exc:
        code = (
            status.HTTP_403_FORBIDDEN
            if "only a human" in str(exc)
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    except ConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    coding.temporal.record_stage(
        session.work_id or session.id,
        stage="approval",
        status="approved",
        detail=f"by={_user.user_id}",
    )
    log.info("approve_session session_id=%s by=%s status=%s", session_id, _user.user_id, session.status)
    return {"item": session.to_dict(), "approvedBy": _user.user_id}


@router.get("/api/v1/dev-agent/sessions/{session_id}/review", response_class=HTMLResponse)
def cliq_session_review_page(
    session_id: str,
    request: Request,
    token: str = Query(...),
) -> HTMLResponse:
    """Built-in review page with full task summary, GitHub link, and double-confirmed Approve/Reject."""
    import os
    from html import escape

    from am_dev_agent.adapters.notifications import sign_action_token, verify_action_token

    if not verify_action_token(session_id, "review", token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid review token")

    cur = _deps(request).coding.get_session(session_id)
    if cur is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")

    gh_org = os.environ.get("DEV_AGENT_GITHUB_ORG", "AM-Portfolio").strip() or "AM-Portfolio"
    repo_name = cur.repo or ""
    full_repo = repo_name if "/" in repo_name else f"{gh_org}/{repo_name}"
    gh_url = cur.pr_url or (
        f"https://github.com/{full_repo}/tree/{cur.branch}"
        if repo_name and cur.branch
        else (f"https://github.com/{full_repo}" if repo_name else "")
    )
    design_waiting = _deps(request).coding.awaiting_design(cur) is not None
    tok_app = "" if design_waiting else sign_action_token(session_id, "approve")
    tok_rej = sign_action_token(session_id, "reject")
    logs_html = "".join(f"<li><code>{escape(line)}</code></li>" for line in (cur.logs or [])[-8:])
    files_html = "".join(f"<li><code>{escape(f)}</code></li>" for f in (cur.changed_files or [])[:20])
    approve_html = (
        f"<p>{escape(_DESIGN_NEEDS_APPROVER)}</p>"
        if design_waiting
        else f'''<form method="post" action="/api/v1/dev-agent/sessions/{escape(session_id)}/action?decision=approve&token={escape(tok_app)}" onsubmit="return confirm('Confirm Approve & Run for {escape(repo_name)} ({escape(cur.branch or '-')})?');">
<button type="submit" class="btn approve">Approve & Run</button></form>'''
    )
    gh_link_html = (
        f'<a class="gh" href="{escape(gh_url)}" target="_blank" rel="noopener">Open on GitHub →</a>'
        if gh_url
        else ""
    )
    prio_lbl = f"P{0 if cur.priority >= 100 else 1 if cur.priority >= 50 else 2}"
    return HTMLResponse(
        f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Review · {escape(repo_name or 'AM Dev Agent')}</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;background:#f8fafc;color:#0f172a;display:flex;justify-content:center;padding:36px 16px;margin:0}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:14px;max-width:640px;width:100%;padding:28px;box-shadow:0 6px 24px rgba(15,23,42,.06)}}
.badge{{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;font-weight:600;background:#eff6ff;color:#1d4ed8;margin-right:6px}}
.meta{{font-size:14px;color:#475569;margin:12px 0 16px;line-height:1.6}}
.box{{background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px 14px;font-size:13px;margin:12px 0}}
.actions{{display:flex;gap:12px;flex-wrap:wrap;align-items:center;margin-top:20px}}
.btn{{border:0;border-radius:8px;padding:10px 20px;font-size:14px;font-weight:600;cursor:pointer;color:#fff}}
.approve{{background:#16a34a}} .reject{{background:#dc2626}}
.gh{{display:inline-block;padding:9px 16px;border-radius:8px;border:1px solid #cbd5e1;color:#0f172a;text-decoration:none;font-size:14px;font-weight:500}}
ul{{margin:6px 0 0 18px;padding:0}}
</style></head>
<body><div class="card">
<div><span class="badge">{escape(prio_lbl)}</span><span class="badge">{escape(cur.status)}</span></div>
<h2 style="margin:10px 0 6px">{escape(repo_name or 'Task Review')}</h2>
<div class="meta"><b>Branch:</b> <code>{escape(cur.branch or '-')}</code> · <b>Phase:</b> <code>{escape(cur.session_policy.phase)}</code></div>
<div class="box"><b>Task & Summary</b><div style="margin-top:6px;white-space:pre-wrap">{escape(cur.task)}</div></div>
{f'<div class="box"><b>Changed Files</b><ul>{files_html}</ul></div>' if files_html else ''}
{f'<div class="box"><b>Recent Activity</b><ul>{logs_html}</ul></div>' if logs_html else ''}
<div class="actions">
{gh_link_html}
{approve_html}
<form method="post" action="/api/v1/dev-agent/sessions/{escape(session_id)}/action?decision=reject&token={escape(tok_rej)}" onsubmit="return confirm('Confirm Reject & Cancel this task?');">
<button type="submit" class="btn reject">Reject</button></form>
</div></div></body></html>"""
    )


@router.get("/api/v1/dev-agent/sessions/{session_id}/action", response_class=HTMLResponse)
def cliq_session_action_confirm(
    session_id: str,
    request: Request,
    decision: str = Query(..., pattern="^(approve|reject)$"),
    token: str = Query(...),
) -> HTMLResponse:
    """Render double-confirmation page before executing Approve or Reject from Zoho Cliq."""
    from html import escape

    from am_dev_agent.adapters.notifications import verify_action_token

    if not verify_action_token(session_id, decision, token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid action token")

    cur = _deps(request).coding.get_session(session_id)
    if cur is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")

    is_approve = decision == "approve"
    verb = "Approve & Run" if is_approve else "Reject & Cancel"
    btn_color = "#16a34a" if is_approve else "#dc2626"
    repo = escape(cur.repo or "-")
    branch = escape(cur.branch or "-")
    task = escape((cur.task or "").strip()[:240])
    cur_status = escape(cur.status)
    return HTMLResponse(
        f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{verb} · AM Dev Agent</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;background:#f8fafc;color:#0f172a;display:flex;justify-content:center;padding:48px 16px}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;max-width:520px;width:100%;padding:24px;box-shadow:0 4px 16px rgba(15,23,42,.06)}}
.meta{{font-size:14px;color:#475569;margin:8px 0 16px;line-height:1.5}}
.btn{{border:0;border-radius:8px;padding:10px 18px;font-size:15px;font-weight:600;cursor:pointer;color:#fff;background:{btn_color}}}
.cancel{{margin-left:10px;color:#475569;text-decoration:none;font-size:14px}}
</style></head>
<body><div class="card">
<h2 style="margin:0 0 8px">Confirm: {verb}</h2>
<div class="meta"><b>Task:</b> {task}<br><b>Repository:</b> {repo} ({branch})<br><b>Current status:</b> {cur_status}</div>
<form method="post" action="/api/v1/dev-agent/sessions/{escape(session_id)}/action?decision={escape(decision)}&token={escape(token)}">
<button type="submit" class="btn">Confirm {verb}</button>
<a class="cancel" href="javascript:window.close()">Close</a>
</form></div></body></html>"""
    )


@router.post("/api/v1/dev-agent/sessions/{session_id}/action", response_class=HTMLResponse)
def cliq_session_action_execute(
    session_id: str,
    request: Request,
    decision: str = Query(..., pattern="^(approve|reject)$"),
    token: str = Query(...),
) -> HTMLResponse:
    """Execute Approve or Reject after double confirmation from the Cliq action page."""
    from html import escape

    from am_dev_agent.adapters.notifications import verify_action_token

    if not verify_action_token(session_id, decision, token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid action token")

    coding = _deps(request).coding
    if decision == "reject":
        session = coding.cancel_session(session_id)
        if session is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
        coding.temporal.record_stage(
            session.work_id or session.id, stage="approval", status="rejected", detail="via=cliq"
        )
        return HTMLResponse(
            f"<html><body style='font-family:system-ui;padding:32px'><h3>Rejected</h3>"
            f"<p>Task cancelled for <b>{escape(session.repo or '-')}</b> ({escape(session.branch or '-')}).</p></body></html>"
        )

    cur = coding.get_session(session_id)
    if cur is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="session not found")
    if coding.awaiting_design(cur) is not None:
        # The link names nobody, so it carries no role.
        return HTMLResponse(
            f"<html><body style='font-family:system-ui;padding:32px'><h3>Cannot Approve</h3>"
            f"<p>{escape(_DESIGN_NEEDS_APPROVER)}</p></body></html>",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    if cur.status in {"queued", "running"}:
        return HTMLResponse(
            f"<html><body style='font-family:system-ui;padding:32px'><h3>Already Approved</h3>"
            f"<p><b>{escape(cur.repo or '-')}</b> ({escape(cur.branch or '-')}) is already <b>{escape(cur.status)}</b>.</p></body></html>"
        )
    try:
        if cur.status == "paused":
            session = coding.resume_session(session_id)
        elif cur.work_id and getattr(coding.work_store.get(cur.work_id), "plan_approved_by", None):
            return HTMLResponse(
                f"<html><body style='font-family:system-ui;padding:32px'><h3>Already Approved</h3>"
                f"<p><b>{escape(cur.repo or '-')}</b> ({escape(cur.branch or '-')}) has an approved design.</p></body></html>"
            )
        else:
            raise BadRequestError(f"session status={cur.status} cannot be approved")
    except (BadRequestError, ConflictError, GuardrailBlockedError) as exc:
        return HTMLResponse(
            f"<html><body style='font-family:system-ui;padding:32px'><h3>Cannot Approve</h3>"
            f"<p>{escape(str(exc))}</p></body></html>",
            status_code=status.HTTP_409_CONFLICT,
        )
    coding.temporal.record_stage(
        session.work_id or session.id, stage="approval", status="approved", detail="via=cliq"
    )
    return HTMLResponse(
        f"<html><body style='font-family:system-ui;padding:32px'><h3>Approved</h3>"
        f"<p><b>{escape(session.repo or '-')}</b> ({escape(session.branch or '-')}) is now <b>{escape(session.status)}</b>.</p></body></html>"
    )


@router.get("/api/v1/dev-agent/sessions/{session_id}/logs")
def session_logs(
    session_id: str,
    request: Request,
    limit: int = 100,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    try:
        logs = service.logs(_deps(request).coding, session_id, limit=limit)
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    return {"items": logs, "sessionId": session_id, "userId": _user.user_id}


@router.get("/api/v1/dev-agent/sessions/{session_id}/prompt")
def session_prompt(
    session_id: str,
    request: Request,
    _user: UserContext = Depends(require_read),
) -> dict[str, Any]:
    """Exact prompt text the coding CLI received (skill routing, rules, contract, task)."""
    try:
        sent = service.prompt_sent(_deps(request).coding, session_id)
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    return {"sessionId": session_id, "userId": _user.user_id, **sent}


@router.get("/api/v1/dev-agent/sessions/{session_id}/events")
async def session_events(
    session_id: str,
    request: Request,
    after: int = Query(0, ge=0),
    stream: bool = Query(False),
    _user: UserContext = Depends(require_read),
) -> Any:
    coding = _deps(request).coding
    try:
        rows = service.events(coding, session_id, after=after)
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc

    if not stream:
        return {
            "items": rows,
            "sessionId": session_id,
            "after": after,
            "userId": _user.user_id,
        }

    frames = sse_frames(
        read=lambda cursor: service.events(coding, session_id, after=cursor),
        live=get_live_events(),
        session_id=session_id,
        after=after,
        disconnected=request.is_disconnected,
        idle_sec=sse_idle_sec(),
        keepalive_sec=sse_keepalive_sec(),
    )
    return StreamingResponse(frames, media_type="text/event-stream")


@router.post("/api/v1/dev-agent/sessions/{session_id}/findings")
def record_finding(
    session_id: str,
    body: RecordFindingBody,
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    try:
        session = service.record_finding(
            _deps(request).coding,
            session_id,
            kind=body.kind.strip(),
            body=body.body,
            query=body.query,
            meta=body.meta,
        )
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    return {"item": session.to_dict(), "userId": _user.user_id}


@router.post("/api/v1/dev-agent/cache/invalidate")
def invalidate_cache(
    request: Request,
    repo: str | None = None,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    removed = service.invalidate_cache(
        _deps(request).coding, repo=(repo or "").strip() or None
    )
    return {"removed": removed, "repo": repo, "userId": _user.user_id}


@router.post("/api/v1/dev-agent/sessions/{session_id}/ask")
def submit_ask(
    session_id: str,
    body: SubmitAskBody,
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    try:
        session = service.submit_ask(
            _deps(request).coding,
            session_id,
            question=body.question,
            options=body.options,
            recommended=body.recommended,
            phase=body.phase,
            skill=body.skill,
            reason=body.reason,
        )
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except BadRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except ConflictError as exc:
        log.warning("session write conflict session_id=%s: %s", session_id, exc)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    log.info(
        "submit_ask session_id=%s status=%s phase=%s options=%s",
        session_id,
        session.status,
        body.phase or "-",
        len(body.options or []),
    )
    return {"item": session.to_dict(), "userId": _user.user_id}


@router.post("/api/v1/dev-agent/sessions/{session_id}/answer")
def answer(
    session_id: str,
    body: AnswerBody,
    request: Request,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    try:
        session = service.answer(
            _deps(request).coding,
            session_id,
            choice=body.choice,
            use_recommended=body.use_recommended,
        )
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except BadRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except ConflictError as exc:
        log.warning("session write conflict session_id=%s: %s", session_id, exc)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    log.info(
        "answer session_id=%s status=%s use_recommended=%s",
        session_id,
        session.status,
        body.use_recommended,
    )
    return {"item": session.to_dict(), "userId": _user.user_id}


class ResumeBody(BaseModel):
    backend: str | None = None  # omit to resume on the same backend


@router.post("/api/v1/dev-agent/sessions/{session_id}/resume")
def resume_session(
    session_id: str,
    request: Request,
    body: ResumeBody | None = None,
    _user: UserContext = Depends(require_mutate),
) -> dict[str, Any]:
    """Continue a paused session (limit hit or worker lost), optionally on another backend."""
    try:
        session = service.resume(
            _deps(request).coding,
            session_id,
            backend=(body.backend if body else None),
        )
    except GuardrailBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
        ) from exc
    except NotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    except BadRequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    log.info("resume session_id=%s status=%s backend=%s", session_id, session.status, session.backend)
    return {"item": session.to_dict(), "userId": _user.user_id}
