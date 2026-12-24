"""Server-sent events for a whole work item: progress changes and stage events."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from am_dev_agent.adapters.event_log.live import LiveEvents
from am_dev_agent.features.sessions.sse import SSE_EXECUTOR

_CLOSED = frozenset({"done", "blocked"})


def _sessions(progress: dict[str, Any]) -> list[tuple[str, str]]:
    """(session id, stage) for every session, oldest first."""
    stage_of = {sid: s["name"] for s in progress["stages"] for sid in s["sessionIds"]}
    return [(sid, stage_of[sid]) for sid in progress.get("timeline", stage_of)]


def _start(progress: dict[str, Any], resume_at: str) -> str | None:
    """The session to follow first: the reconnect's, else the current stage's latest."""
    ordered = _sessions(progress)
    if resume_at in [sid for sid, _ in ordered]:
        return resume_at
    current = [sid for sid, stage in ordered if stage == progress["currentStage"]]
    if current:
        return current[-1]
    return ordered[-1][0] if ordered else None


def _frame(payload: dict[str, Any], event_id: str | None = None) -> str:
    head = f"id: {event_id}\n" if event_id else ""
    return f"{head}data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def work_frames(
    *,
    read_progress: Callable[[], dict[str, Any]],
    read_events: Callable[[str, int], list[dict[str, Any]]],
    live: LiveEvents,
    cursor: str,
    disconnected: Callable[[], Awaitable[bool]],
    keepalive_sec: float = 15.0,
    poll_sec: float = 1.0,
) -> AsyncIterator[str]:
    """Stays open while waiting for approval; closes on done, blocked or disconnect.

    `cursor` is the last event id received, "<sessionId>:<events read>".
    """
    loop = asyncio.get_running_loop()
    resume_at, _, raw = (cursor or "").rpartition(":")
    offsets = {resume_at: int(raw)} if resume_at and raw.isdigit() else {}
    followed: str | None = None
    sent_progress: dict[str, Any] | None = None
    sub = subscribed = None
    last_sent = time.monotonic()
    progress: dict[str, Any] = {}
    read_at = float("-inf")
    try:
        while not await disconnected():
            # Events wake us often; the snapshot is the heavy read, so it is throttled.
            if time.perf_counter() - read_at >= poll_sec:
                progress = await asyncio.to_thread(read_progress)
                read_at = time.perf_counter()
            if followed is None:
                followed = _start(progress, resume_at if offsets else "")
            if followed is not None and followed != subscribed:  # subscribe before reading, so no wakeup is lost
                if sub is not None:
                    sub.close()
                sub = await loop.run_in_executor(SSE_EXECUTOR, live.subscribe, followed)
                subscribed = followed
            if progress != sent_progress:
                yield _frame({"type": "progress", "progress": progress})
                sent_progress, last_sent = progress, time.monotonic()
            ordered = _sessions(progress)
            ids = [sid for sid, _ in ordered]
            for sid, stage in ordered[ids.index(followed) if followed in ids else len(ids):]:
                seen = offsets.get(sid, 0)
                for event in await asyncio.to_thread(read_events, sid, seen):
                    seen += 1
                    yield _frame(
                        {"type": "event", "stage": stage, "sessionId": sid, "event": event},
                        f"{sid}:{seen}",
                    )
                    last_sent = time.monotonic()
                offsets[sid], followed = seen, sid
            if progress["state"] in _CLOSED:
                break
            if time.monotonic() - last_sent >= keepalive_sec:
                yield ": keepalive\n\n"
                last_sent = time.monotonic()
            if sub is not None:
                await loop.run_in_executor(SSE_EXECUTOR, sub.wait, min(poll_sec, live.max_wait))
            await asyncio.sleep(poll_sec if sub is None else 0)
    finally:
        if sub is not None:
            sub.close()
