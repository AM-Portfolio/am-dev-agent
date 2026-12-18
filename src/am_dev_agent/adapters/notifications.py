"""Zoho Cliq card & GitHub notifications for plan review / approval gates."""

from __future__ import annotations

import hashlib
import hmac
import os
from typing import Any

import requests

from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("notifications")
_CLIQ_VARS = ("ZOHO_CLIQ_WEBHOOK_URL", "CLIQ_WEBHOOK_URL", "DEV_AGENT_NOTIFY_WEBHOOK_URL")


def _action_secret() -> str:
    return (
        os.environ.get("DEV_AGENT_WEBHOOK_SECRET", "").strip()
        or os.environ.get("DEV_AGENT_JWT_SECRET", "").strip()
    )


def sign_action_token(session_id: str, decision: str) -> str:
    """Create an HMAC-SHA256 token for one-click Cliq Approve/Reject links."""
    secret = _action_secret()
    if not secret:
        return ""
    msg = f"{session_id}:{decision}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_action_token(session_id: str, decision: str, token: str) -> bool:
    secret = _action_secret()
    if not secret or not token:
        return False
    expected = sign_action_token(session_id, decision)
    return hmac.compare_digest(expected, token.strip())


def build_cliq_card(
    *,
    session_id: str,
    work_id: str | None,
    repo: str,
    branch: str,
    priority_label: str,
    summary: str,
    review_url: str,
    public_url: str,
) -> dict[str, Any]:
    """Build a Zoho Cliq card payload with Review Plan, Approve, and Reject buttons."""
    base = public_url.rstrip("/")
    tok_app = sign_action_token(session_id, "approve")
    tok_rej = sign_action_token(session_id, "reject")
    approve_url = (
        f"{base}/api/v1/dev-agent/sessions/{session_id}/action?decision=approve&token={tok_app}"
    )
    reject_url = (
        f"{base}/api/v1/dev-agent/sessions/{session_id}/action?decision=reject&token={tok_rej}"
    )

    lines = [
        f"*Repo:* `{repo}` (`{branch}`)",
        f"*Priority:* `{priority_label}` · *Session:* `{session_id}`"
        + (f" · *Work:* `{work_id}`" if work_id else ""),
    ]
    if summary:
        lines.append(f"\n{summary[:600]}")

    buttons: list[dict[str, Any]] = []
    if review_url:
        buttons.append(
            {
                "label": "Review Plan",
                "type": "+",
                "action": {"type": "open.url", "data": {"web": review_url}},
            }
        )
    buttons.append(
        {
            "label": "Approve",
            "type": "+",
            "action": {"type": "open.url", "data": {"web": approve_url}},
        }
    )
    buttons.append(
        {
            "label": "Reject",
            "type": "-",
            "action": {"type": "open.url", "data": {"web": reject_url}},
        }
    )
    return {
        "text": "\n".join(lines),
        "card": {
            "title": f"AM Dev Agent · {priority_label} Review Required ({repo})",
            "theme": "modern-inline",
        },
        "buttons": buttons,
    }


def notify_approval_needed(
    *,
    session_id: str,
    work_id: str | None,
    repo: str,
    branch: str,
    sha: str,
    run_url: str,
    priority_label: str,
    summary: str = "",
    review_url: str = "",
) -> list[str]:
    """Send a Zoho Cliq card (with Review Plan / Approve / Reject) + optional GitHub comment."""
    sent: list[str] = []
    gh_org = os.environ.get("DEV_AGENT_GITHUB_ORG", "AM-Portfolio").strip() or "AM-Portfolio"
    full_repo = repo if "/" in repo else f"{gh_org}/{repo}"
    effective_review_url = (
        review_url
        or (f"https://github.com/{full_repo}/tree/{branch}" if repo and branch else "")
        or run_url
    )
    public_url = os.environ.get("DEV_AGENT_PUBLIC_URL", "https://am-dev.asrax.in").strip()

    cliq_url = next(
        (os.environ.get(v, "").strip() for v in _CLIQ_VARS if os.environ.get(v, "").strip().startswith("https://")),
        "",
    )
    if cliq_url:
        card = build_cliq_card(
            session_id=session_id,
            work_id=work_id,
            repo=repo,
            branch=branch,
            priority_label=priority_label,
            summary=summary,
            review_url=effective_review_url,
            public_url=public_url,
        )
        try:
            r = requests.post(cliq_url, json=card, timeout=8)
            if r.ok:
                sent.append("cliq")
            else:
                log.warning("cliq notify status=%s body=%s", r.status_code, r.text[:200])
        except Exception as exc:  # noqa: BLE001
            log.warning("cliq notify failed session_id=%s: %s", session_id, exc)

    gh_token = (
        os.environ.get("GIT_TOKEN", "").strip()
        or os.environ.get("AM_GITHUB_PAT", "").strip()
        or os.environ.get("GITHUB_TOKEN", "").strip()
    )
    if gh_token and repo and sha and sha != "latest":
        try:
            r = requests.post(
                f"https://api.github.com/repos/{full_repo}/commits/{sha}/comments",
                headers={
                    "Authorization": f"Bearer {gh_token}",
                    "Accept": "application/vnd.github+json",
                },
                json={
                    "body": (
                        f"[AM Dev Agent] {priority_label} awaiting review ({branch})\n"
                        f"- Session: `{session_id}` (Work: `{work_id or '-'}`)\n"
                        f"- Review: {effective_review_url}\n"
                        f"- Approve via MCP: `dev_agent_approve_session(session_id=\"{session_id}\")`"
                    )
                },
                timeout=5,
            )
            if r.ok:
                sent.append("github_commit_comment")
        except Exception as exc:  # noqa: BLE001
            log.warning("github commit comment failed session_id=%s: %s", session_id, exc)

    if not sent:
        log.info(
            "approval_needed (no external notifier configured): session=%s repo=%s branch=%s",
            session_id,
            repo,
            branch,
        )
    return sent
