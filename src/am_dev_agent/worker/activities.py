"""Temporal activities — AcceptWork calls the same WorkIntake path."""

from __future__ import annotations

from typing import Any

from am_dev_agent.adapters.intake.models import WorkRequest
from am_dev_agent.adapters.intake.service import WorkIntake
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("worker.activities")


def accept_work(
    intake: WorkIntake,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Normalize Temporal payload → WorkRequest → WorkIntake.accept."""
    log.info(
        "AcceptWorkActivity start backend=%s repo=%s",
        payload.get("backend") or "codex",
        payload.get("repo") or "-",
    )
    req = WorkRequest(
        source="temporal",
        backend=str(payload.get("backend") or "codex"),
        task=str(payload.get("task") or "").strip(),
        requester=str(payload.get("requester") or "temporal"),
        repo=(str(payload["repo"]).strip() if payload.get("repo") else None),
        autonomy=payload.get("autonomy"),
        phase=payload.get("phase"),
        wait_timeout_sec=payload.get("wait_timeout_sec"),
        gates=payload.get("gates"),
        skills=payload.get("skills"),
        priority=int(payload.get("priority") or 0),
        idempotency_key=(
            str(payload.get("idempotencyKey") or payload.get("idempotency_key") or "")
            .strip()
            or None
        ),
        callback_url=payload.get("callbackUrl") or payload.get("callback_url"),
        external_ref=payload.get("externalRef") or payload.get("external_ref"),
    )
    if not req.idempotency_key:
        # Temporal retries need a stable key — derive from workflow id if provided
        wf = payload.get("workflowId") or payload.get("runId")
        if wf:
            req.idempotency_key = f"temporal:{wf}"
        else:
            raise ValueError("idempotencyKey required for temporal ingress")
    result = intake.accept(req)
    log.info(
        "AcceptWorkActivity done session_id=%s status=%s reused=%s",
        result.session_id,
        result.status,
        result.reused,
    )
    return {
        "sessionId": result.session_id,
        "status": result.status,
        "reused": result.reused,
        "source": "temporal",
        "queue": result.queue,
    }


try:
    from temporalio import activity

    @activity.defn(name="AcceptWorkActivity")
    async def accept_work_activity(payload: dict[str, Any]) -> dict[str, Any]:
        """Registered activity — worker must inject intake via activity environment.

        Default implementation POSTs to local API when TEMPORAL worker has no
        in-process registry; for unit tests call accept_work(intake, payload) directly.
        """
        import os

        import requests

        base = os.environ.get("DEV_AGENT_URL", "http://127.0.0.1:8095").rstrip("/")
        # Prefer internal intake HTTP via sessions with temporal marker is not ideal;
        # worker embeds registry in __main__ and should call accept_work in-process.
        # This HTTP fallback uses webhook path with Temporal identity.
        body = {
            "backend": payload.get("backend") or "codex",
            "task": payload.get("task"),
            "repo": payload.get("repo"),
            "requester": payload.get("requester") or "temporal",
            "priority": payload.get("priority") or 0,
            "idempotencyKey": payload.get("idempotencyKey")
            or payload.get("idempotency_key")
            or f"temporal:{payload.get('workflowId') or payload.get('runId') or 'unknown'}",
            "phase": payload.get("phase"),
            "autonomy": payload.get("autonomy"),
            "externalRef": payload.get("externalRef") or "temporal",
        }
        # Temporal worker should set DEV_AGENT_INTAKE_MODE=inprocess and use accept_work.
        # HTTP fallback hits sessions API with a service token if configured.
        headers = {"Content-Type": "application/json"}
        tok = os.environ.get("DEV_AGENT_SERVICE_TOKEN", "").strip()
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        headers["Idempotency-Key"] = body["idempotencyKey"]
        resp = requests.post(
            f"{base}/api/v1/dev-agent/sessions",
            json={
                "backend": body["backend"],
                "task": body["task"],
                "repo": body.get("repo"),
                "autonomy": body.get("autonomy"),
                "phase": body.get("phase"),
            },
            headers=headers,
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
        return {
            "sessionId": data.get("sessionId") or data.get("item", {}).get("id"),
            "status": data.get("item", {}).get("status"),
            "source": "temporal",
            "via": "http_fallback",
        }

except ImportError:
    accept_work_activity = None  # type: ignore[misc, assignment]
