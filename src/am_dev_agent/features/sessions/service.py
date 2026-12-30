"""Sessions slice service."""

from __future__ import annotations

from typing import Any

from am_dev_agent.adapters.coding.runtime import compose_prompt
from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.shared.errors import NotFoundError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("sessions.service")


def start(
    coding: CodingBackendRegistry,
    *,
    backend: str,
    task: str,
    requester: str,
    repo: str | None,
    host_launchers: bool,
    autonomy: str | None = None,
    phase: str | None = None,
    wait_timeout_sec: int | None = None,
    gates: dict[str, str] | None = None,
    skills: dict[str, list[str]] | None = None,
) -> CodingSession:
    return coding.start_session(
        backend=backend,
        task=task,
        requester=requester,
        repo=repo,
        host_launchers=host_launchers,
        autonomy=autonomy,
        phase=phase,
        wait_timeout_sec=wait_timeout_sec,
        gates=gates,
        skills=skills,
    )


def get(coding: CodingBackendRegistry, session_id: str) -> CodingSession:
    session = coding.get_session(session_id)
    if session is None:
        raise NotFoundError("not found")
    return session


def list_sessions(coding: CodingBackendRegistry, *, limit: int) -> list[CodingSession]:
    return coding.list_sessions(limit=limit)


def cancel(coding: CodingBackendRegistry, session_id: str) -> CodingSession:
    session = coding.cancel_session(session_id)
    if session is None:
        raise NotFoundError("not found")
    log.info("cancel session_id=%s", session_id)
    return session


def resume(
    coding: CodingBackendRegistry, session_id: str, *, backend: str | None = None
) -> CodingSession:
    log.info("resume session_id=%s backend=%s", session_id, backend or "same")
    return coding.resume_session(session_id, backend=backend)


def logs(coding: CodingBackendRegistry, session_id: str, *, limit: int) -> list[str]:
    rows = coding.session_logs(session_id, limit=limit)
    if rows is None:
        raise NotFoundError("not found")
    return rows


def record_finding(
    coding: CodingBackendRegistry,
    session_id: str,
    *,
    kind: str,
    body: str,
    query: str | None = None,
    meta: dict[str, Any] | None = None,
) -> CodingSession:
    return coding.record_finding(
        session_id, kind=kind, query=query, body=body, meta=meta
    )


def invalidate_cache(
    coding: CodingBackendRegistry, *, repo: str | None = None
) -> int:
    return coding.invalidate_cache(repo=repo)


def submit_ask(
    coding: CodingBackendRegistry,
    session_id: str,
    *,
    question: str,
    options: list[str],
    recommended: str | None = None,
    phase: str | None = None,
    skill: str | None = None,
    reason: str = "",
) -> CodingSession:
    log.info(
        "submit_ask session_id=%s phase=%s skill=%s option_count=%s",
        session_id,
        phase or "-",
        skill or "-",
        len(options or []),
    )
    return coding.submit_ask(
        session_id,
        question=question,
        options=options,
        recommended=recommended,
        phase=phase,
        skill=skill,
        reason=reason,
    )


def answer(
    coding: CodingBackendRegistry,
    session_id: str,
    *,
    choice: str | None = None,
    use_recommended: bool = False,
) -> CodingSession:
    log.info(
        "answer session_id=%s use_recommended=%s has_choice=%s",
        session_id,
        use_recommended,
        bool((choice or "").strip()),
    )
    return coding.answer(
        session_id, choice=choice, use_recommended=use_recommended
    )


def events(
    coding: CodingBackendRegistry, session_id: str, *, after: int = 0
) -> list[dict[str, Any]]:
    rows = coding.session_events(session_id, after=after)
    if rows is None:
        raise NotFoundError("not found")
    return rows


def prompt_sent(coding: CodingBackendRegistry, session_id: str) -> dict[str, Any]:
    """The prompt the coding CLI got (last `prompt_sent` event), else a preview.

    `sent` is False for the preview: the session was never spawned (dry run, queued),
    so this is the text a first spawn would send.
    """
    rows = events(coding, session_id)
    for ev in reversed(rows):
        if ev.get("type") == "prompt_sent":
            return {"prompt": ev.get("prompt", ""), "chars": ev.get("chars", 0), "sent": True}
    session = coding.get_session(session_id)
    if session is None:
        raise NotFoundError("not found")
    text = compose_prompt(session, None)
    return {"prompt": text, "chars": len(text), "sent": False}
