"""Server-sent-events loop for a session's event log (no FastAPI imports)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from am_dev_agent.adapters.event_log.live import LiveEvents

# Dedicated pool so blocked waits cannot starve other asyncio.to_thread users.
SSE_EXECUTOR = ThreadPoolExecutor(max_workers=64, thread_name_prefix="sse-wait")
MAX_SLICE_SEC = 1.0  # bounds disconnect latency; waits on one subscription are not busy polling


async def sse_frames(
    *,
    read: Callable[[int], list[dict[str, Any]]],
    live: LiveEvents,
    session_id: str,
    after: int,
    disconnected: Callable[[], Awaitable[bool]],
    idle_sec: float,
    keepalive_sec: float = 15.0,
) -> AsyncIterator[str]:
    """Yield `data:` frames for events after the cursor, plus keepalive comments.

    Subscribes before the first read: a publish landing mid-read stays queued and
    wakes the next wait immediately. Stops after idle_sec without events or on disconnect.
    """
    loop = asyncio.get_running_loop()
    pending = loop.run_in_executor(SSE_EXECUTOR, live.subscribe, session_id)
    try:
        sub = await pending
    except asyncio.CancelledError:
        # Cancelled mid-subscribe: close the subscription once it exists.
        pending.add_done_callback(lambda f: f.exception() is None and f.result().close())
        raise
    slice_sec = min(live.max_wait, MAX_SLICE_SEC)
    cursor = after
    last_event = last_sent = time.monotonic()
    try:
        while not await disconnected():
            batch = await asyncio.to_thread(read, cursor)
            now = time.monotonic()
            if batch:
                for ev in batch:
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                cursor += len(batch)
                last_event = last_sent = now
            elif now - last_event >= idle_sec:
                break
            elif now - last_sent >= keepalive_sec:
                yield ": keepalive\n\n"
                last_sent = now
            await loop.run_in_executor(SSE_EXECUTOR, sub.wait, slice_sec)
    finally:
        sub.close()
