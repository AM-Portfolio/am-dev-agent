"""Best-effort user notifications for awaiting_approval / PR events."""

from __future__ import annotations

import os
from typing import Any

import requests

from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("notifications")


def notify_approval_needed(
    *,
    session_id: str,
    work_id: str | None,
    repo: str,
    branch: str,
    sha: str,
    run_url: str,
    priority_label: str,
) -> list[str]:
    """Notify configured channels + GitHub commit/PR when a CI failure awaits approval."""
    sent: list[str] = []
    approve_path = f"/api/v1/dev-agent/sessions/{session_id}/approve"
    msg = (
        f"[AM Dev Agent] {priority_label} CI failure awaiting approval\n"
        f"- Repo: {repo} ({branch})\n"
        f"- Session: {session_id} (Work: {work_id or '-'})\n"
        f"- Run: {run_url or sha}\n"
        f"- Approve via MCP: dev_agent_approve_session(session_id=\"{session_id}\")\n"
        f"- Approve via API: POST {approve_path}"
    )

    webhook_url = os.environ.get("DEV_AGENT_NOTIFY_WEBHOOK_URL", "").strip()
    if webhook_url:
        try:
            r = requests.post(
                webhook_url,
                json={
                    "text": msg,
                    "sessionId": session_id,
                    "workId": work_id,
                    "repo": repo,
                    "branch": branch,
                    "priorityLabel": priority_label,
                    "runUrl": run_url,
                    "approvePath": approve_path,
                    "mcpTool": "dev_agent_approve_session",
                },
                timeout=5,
            )
            if r.ok:
                sent.append("webhook")
        except Exception as exc:  # noqa: BLE001
            log.warning("notify webhook failed session_id=%s: %s", session_id, exc)

    gh_token = (
        os.environ.get("GIT_TOKEN", "").strip()
        or os.environ.get("AM_GITHUB_PAT", "").strip()
        or os.environ.get("GITHUB_TOKEN", "").strip()
    )
    gh_org = os.environ.get("DEV_AGENT_GITHUB_ORG", "AM-Portfolio").strip() or "AM-Portfolio"
    if gh_token and repo and sha and sha != "latest":
        full_repo = repo if "/" in repo else f"{gh_org}/{repo}"
        try:
            r = requests.post(
                f"https://api.github.com/repos/{full_repo}/commits/{sha}/comments",
                headers={
                    "Authorization": f"Bearer {gh_token}",
                    "Accept": "application/vnd.github+json",
                },
                json={"body": msg},
                timeout=5,
            )
            if r.ok:
                sent.append("github_commit_comment")
            else:
                log.warning(
                    "github commit comment status=%s repo=%s sha=%s",
                    r.status_code,
                    full_repo,
                    sha[:7],
                )
        except Exception as exc:  # noqa: BLE001
            log.warning("github commit comment failed session_id=%s: %s", session_id, exc)

    if not sent:
        log.info("approval_needed (no external notifier configured): %s", msg.replace("\n", " | "))
    return sent
