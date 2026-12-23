"""Webhook ingress — HMAC-signed work admission (not Keycloak roles)."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse

from am_dev_agent.adapters.intake.models import WorkRequest
from am_dev_agent.features.webhooks.models import N8nWorkBody, WebhookWorkBody
from am_dev_agent.shared.config import bypass_auth, webhook_max_body, webhook_secret
from am_dev_agent.shared.deps import AppDeps
from am_dev_agent.shared.errors import BadRequestError, GuardrailBlockedError, NotFoundError
from am_dev_agent.shared.logging_setup import get_logger

router = APIRouter(tags=["webhooks"])
log = get_logger("webhooks")


def _deps(request: Request) -> AppDeps:
    return request.app.state.deps


def _verify_signature(raw: bytes, signature: str | None) -> None:
    secret = webhook_secret()
    if not secret:
        if bypass_auth():
            log.debug("webhook signature skipped (bypass_auth, no secret)")
            return
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="DEV_AGENT_WEBHOOK_SECRET not configured",
        )
    if not signature:
        log.warning("webhook signature missing")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing X-AM-Signature",
        )
    sig = signature.strip()
    if sig.lower().startswith("sha256="):
        sig = sig.split("=", 1)[1].strip()
    expected = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        log.warning("webhook signature invalid")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid webhook signature",
        )
    log.debug("webhook signature ok bytes=%s", len(raw))


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, GuardrailBlockedError):
        return HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc))
    if isinstance(exc, NotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, BadRequestError):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


async def _read_body(request: Request) -> bytes:
    raw = await request.body()
    if len(raw) > webhook_max_body():
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="webhook body too large",
        )
    return raw


@router.post("/api/v1/dev-agent/webhooks/work")
async def webhook_work(
    request: Request,
    x_am_signature: str | None = Header(default=None, alias="X-AM-Signature"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    raw = await _read_body(request)
    _verify_signature(raw, x_am_signature)
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid JSON body"
        ) from exc
    try:
        body = WebhookWorkBody.model_validate(data)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    key = (idempotency_key or body.idempotencyKey or "").strip() or None
    if not key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="idempotencyKey required for webhook ingress",
        )

    req = WorkRequest(
        source="webhook",
        backend=body.backend,
        task=body.task,
        requester=body.requester or "webhook",
        repo=body.repo,
        autonomy=body.autonomy,
        phase=body.phase,
        wait_timeout_sec=body.wait_timeout_sec,
        gates=body.gates,
        skills=body.skills,
        priority=body.priority,
        idempotency_key=key,
        callback_url=body.callbackUrl,
        external_ref=body.externalRef,
    )
    try:
        result = _deps(request).intake.accept(req)
    except (BadRequestError, NotFoundError, GuardrailBlockedError) as exc:
        log.warning("webhook_work rejected: %s", exc)
        raise _http(exc) from exc

    log.info(
        "webhook_work accepted session_id=%s reused=%s backend=%s",
        result.session_id,
        result.reused,
        body.backend,
    )
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={
            "sessionId": result.session_id,
            "status": result.status,
            "reused": result.reused,
            "item": result.item,
            "queue": result.queue,
            "source": "webhook",
        },
    )


@router.post("/api/v1/dev-agent/webhooks/n8n")
async def webhook_n8n(
    request: Request,
    x_am_signature: str | None = Header(default=None, alias="X-AM-Signature"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    raw = await _read_body(request)
    _verify_signature(raw, x_am_signature)
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid JSON body"
        ) from exc
    # n8n often wraps under "body" or flattens
    if isinstance(data.get("body"), dict):
        data = {**data, **data["body"]}
    try:
        body = N8nWorkBody.model_validate(data)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    key = (idempotency_key or body.idempotencyKey or "").strip() or None
    if not key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="idempotencyKey required for webhook ingress",
        )

    req = WorkRequest(
        source="webhook",
        backend=body.backend or "codex",
        task=body.task,
        requester=body.requester or "n8n",
        repo=body.repo,
        autonomy=body.autonomy,
        phase=body.phase,
        priority=body.priority,
        idempotency_key=key,
        callback_url=body.callbackUrl,
        external_ref=body.externalRef or "n8n",
    )
    try:
        result = _deps(request).intake.accept(req)
    except (BadRequestError, NotFoundError, GuardrailBlockedError) as exc:
        log.warning("webhook_n8n rejected: %s", exc)
        raise _http(exc) from exc

    log.info(
        "webhook_n8n accepted session_id=%s reused=%s backend=%s",
        result.session_id,
        result.reused,
        body.backend or "codex",
    )
    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={
            "sessionId": result.session_id,
            "status": result.status,
            "reused": result.reused,
            "item": result.item,
            "queue": result.queue,
            "source": "webhook",
            "via": "n8n",
        },
    )


def _branch_priority(branch: str) -> tuple[str, int]:
    b = (branch or "").strip().lower()
    if b in {"main", "master"}:
        return "P0", 100
    if b == "develop":
        return "P1", 50
    return "P2", 0


@router.post("/api/v1/dev-agent/webhooks/github-failure")
async def webhook_github_failure(
    request: Request,
    x_am_signature: str | None = Header(default=None, alias="X-AM-Signature"),
) -> JSONResponse:
    """Enqueue failed main/develop PR or CI/deploy runs at P0 (main) / P1 (develop)."""
    raw = await _read_body(request)
    _verify_signature(raw, x_am_signature)
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid JSON body"
        ) from exc

    repo = str(
        data.get("repo")
        or (data.get("repository") or {}).get("name")
        or ""
    ).strip()
    pr = data.get("pull_request") or {}
    wf = data.get("workflow_run") or {}
    branch = str(
        data.get("branch")
        or (pr.get("base") or {}).get("ref")
        or wf.get("head_branch")
        or ""
    ).strip()
    if not repo or not branch:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="repo and branch are required",
        )
    sha = str(data.get("sha") or wf.get("head_sha") or (pr.get("head") or {}).get("sha") or "latest").strip()
    url = str(data.get("url") or wf.get("html_url") or pr.get("html_url") or "").strip()
    label, priority = _branch_priority(branch)
    task = str(data.get("task") or f"Fix failed {branch} check/PR ({label}) {url}".strip())
    key = str(data.get("idempotencyKey") or f"gh-fail:{repo}:{branch}:{sha}").strip()
    require_approval = bool(data.get("requireApproval", True))

    if require_approval:
        import time as _time
        from am_dev_agent.adapters.coding.remote_session import new_remote_session
        from am_dev_agent.adapters.session_policy.policy import default_session_policy
        from am_dev_agent.adapters.git_worktree.naming import derive_slug, kind_for
        from am_dev_agent.adapters.workflow.service import (
            get_or_create_work_item,
            stage_instruction,
        )

        coding = _deps(request).coding
        existing_id = _deps(request).intake.idempotency.get(key)
        if existing_id:
            existing = coding.store.get(existing_id)
            if existing is not None:
                return JSONResponse(
                    status_code=status.HTTP_202_ACCEPTED,
                    content={
                        "sessionId": existing.id,
                        "status": existing.status,
                        "pauseReason": existing.pause_reason,
                        "approvalRequired": True,
                        "reused": True,
                        "priority": priority,
                        "priorityLabel": label,
                        "branch": branch,
                        "item": existing.to_dict(),
                    },
                )
        sid = coding.store.new_id()
        # A CI fix also starts as a design: say so, or the session edits code and fails.
        slug = data.get("slug") or derive_slug(task, None, kind=kind_for(task))
        sess = new_remote_session(
            session_id=sid,
            backend=str(data.get("backend") or "claude-code"),
            task=(
                f"{task}\n\nStage requirements (plan): {stage_instruction('plan', slug)} "
                "Do not change code yet."
            ),
            requester="github-ci",
            repo=repo,
            slug=slug,
        )
        sess.status = "paused"
        sess.pause_reason = "awaiting_approval"
        sess.docs_only = True  # it plans first; the fix runs after approval
        sess.priority = priority
        sess.session_policy = default_session_policy(autonomy="autonomous", phase="plan")
        sess.updated_at = _time.time()
        wi = get_or_create_work_item(
            coding.work_store,
            coding.workflow_engine,
            repo=repo,
            slug=sess.slug or sid,
            branch=sess.branch or "",
        )
        sess.work_id = wi.id
        sess.logs.append(f"awaiting_approval: {label} failure on {branch} ({url or sha})")
        stored = coding.store.put(sess)
        _deps(request).intake.idempotency.put_if_absent(key, stored.id)
        coding.temporal.start_coding_session(
            wi.id,
            {
                "sessionId": stored.id,
                "workId": wi.id,
                "repo": repo,
                "backend": stored.backend,
                "task": task,
                "branch": branch,
                "phase": "plan",
                "autonomy": "autonomous",
                "priority": priority,
                "priorityLabel": label,
            },
        )
        coding.temporal.record_stage(
            wi.id,
            stage="approval",
            status="awaiting_approval",
            detail=f"session={stored.id} {url or sha}",
        )
        from am_dev_agent.adapters.notifications import notify_approval_needed

        notified = notify_approval_needed(
            session_id=stored.id,
            work_id=wi.id,
            repo=repo,
            branch=branch,
            sha=sha,
            run_url=url,
            priority_label=label,
        )
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content={
                "sessionId": stored.id,
                "status": stored.status,
                "pauseReason": stored.pause_reason,
                "approvalRequired": True,
                "reused": False,
                "priority": priority,
                "priorityLabel": label,
                "branch": branch,
                "approveEndpoint": f"/api/v1/dev-agent/sessions/{stored.id}/approve",
                "mcpTool": "dev_agent_approve_session",
                "notifiedChannels": notified,
                "item": stored.to_dict(),
            },
        )

    req = WorkRequest(
        source="webhook",
        backend=str(data.get("backend") or "claude-code"),
        task=task,
        requester="github-ci",
        repo=repo,
        autonomy="autonomous",
        phase="implement",
        priority=priority,
        idempotency_key=key,
        external_ref=url or f"github:{repo}:{branch}",
    )
    try:
        result = _deps(request).intake.accept(req)
    except (BadRequestError, NotFoundError, GuardrailBlockedError) as exc:
        raise _http(exc) from exc

    return JSONResponse(
        status_code=status.HTTP_202_ACCEPTED,
        content={
            "sessionId": result.session_id,
            "status": result.status,
            "reused": result.reused,
            "priority": priority,
            "priorityLabel": label,
            "branch": branch,
            "item": result.item,
            "queue": result.queue,
        },
    )
