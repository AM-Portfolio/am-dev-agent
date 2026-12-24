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
    """Create an HMAC-SHA256 token for Cliq review / Approve / Reject links."""
    secret = _action_secret()
    if not secret:
        return ""
    msg = f"{session_id}:{decision}".encode()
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
    title: str,
    repo: str,
    branch: str,
    priority_label: str,
    summary: str,
    review_url: str,
    public_url: str,
) -> dict[str, Any]:
    """Build a short Zoho Cliq card with a single 'Review & Decide' button."""
    del review_url  # shown inside the built-in review page along with Approve/Reject
    base = public_url.rstrip("/")
    tok_rev = sign_action_token(session_id, "review")
    page_url = f"{base}/api/v1/dev-agent/sessions/{session_id}/review?token={tok_rev}"

    clean_title = (title or f"Fix CI failure in {repo}").strip()[:100]
    short_sum = (summary or "").strip()[:140]
    text = f"*{clean_title}*\n`{repo}` · `{branch}` · `{priority_label}`"
    if short_sum:
        text += f"\n{short_sum}"

    return {
        "text": text,
        "card": {
            "title": f"AM Dev Agent · {priority_label} Review ({repo})",
            "theme": "modern-inline",
        },
        "buttons": [
            {
                "label": "Review & Decide",
                "type": "+",
                "action": {"type": "open.url", "data": {"web": page_url}},
            }
        ],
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
    title: str = "",
    summary: str = "",
    review_url: str = "",
) -> list[str]:
    """Send a short Zoho Cliq card opening the built-in Review & Decide page."""
    del work_id
    sent: list[str] = []
    gh_org = os.environ.get("DEV_AGENT_GITHUB_ORG", "AM-Portfolio").strip() or "AM-Portfolio"
    full_repo = repo if "/" in repo else f"{gh_org}/{repo}"
    effective_review_url = (
        review_url
        or (f"https://github.com/{full_repo}/tree/{branch}" if repo and branch else "")
        or run_url
    )
    public_url = os.environ.get("DEV_AGENT_PUBLIC_URL", "https://am-dev.asrax.in").strip()
    display_title = title or f"Fix failed {branch} check in {repo}"

    cliq_url = next(
        (
            os.environ.get(v, "").strip()
            for v in _CLIQ_VARS
            if os.environ.get(v, "").strip().startswith("https://")
        ),
        "",
    )
    if cliq_url:
        card = build_cliq_card(
            session_id=session_id,
            title=display_title,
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
                        f"[AM Dev Agent] {priority_label} awaiting review: **{display_title}**\n"
                        f"- Branch: `{branch}`\n"
                        f"- Review: {effective_review_url}"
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
            "approval_needed (no external notifier configured): title=%s repo=%s branch=%s",
            display_title,
            repo,
            branch,
        )
    return sent


def notify_design_waiting(
    *, session_id: str, work_id: str, repo: str, branch: str, slug: str,
    priority: int, plan_result: dict | None,
) -> None:
    """Tell a person a design waits for approval. Never fails the caller."""
    plan = (plan_result or {}).get("plan") or plan_result or {}
    summary = str(plan.get("summary") or "") if isinstance(plan, dict) else ""
    try:
        notify_approval_needed(
            session_id=session_id,
            work_id=work_id,
            repo=repo,
            branch=branch,
            sha="latest",
            run_url="",
            priority_label=f"P{0 if priority >= 100 else 1 if priority >= 50 else 2}",
            title=f"Approve design for {slug} in {repo}",
            summary=summary or f"Plan completed for {slug}; ready for review.",
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("design notification failed session_id=%s: %s", session_id, exc)
