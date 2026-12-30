"""Background thread that runs dispatch passes every DEV_AGENT_DISPATCH_INTERVAL_SEC
and, on the same thread, a reaper pass every DEV_AGENT_REAP_INTERVAL_SEC.

Started by the app only when DEV_AGENT_EXECUTION=remote; stop() ends it promptly. An
error in either pass is logged and never ends the loop.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from am_dev_agent.shared import config
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("dispatch.thread")


class DispatchThread:
    def __init__(
        self,
        tick: Callable[[], int],
        *,
        interval_sec: float | None = None,
        reap: Callable[[], Any] | None = None,
        reap_interval_sec: float | None = None,
    ) -> None:
        self._tick = tick
        self._interval = interval_sec if interval_sec is not None else config.dispatch_interval_sec()
        self._reap = reap
        self._reap_interval = (
            reap_interval_sec if reap_interval_sec is not None else config.reap_interval_sec()
        )
        self._next_reap = 0.0  # first pass right away
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="dev-agent-dispatch", daemon=True)
        self._thread.start()
        log.info("dispatch thread started interval=%ss", self._interval)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        log.info("dispatch thread stopped")

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                launched = self._tick()
                if launched:
                    log.info("dispatch pass launched=%s", launched)
            except Exception:  # the loop must survive a bad pass
                log.exception("dispatch pass failed")
            self._maybe_reap()
            self._stop.wait(self._interval)

    def _maybe_reap(self) -> None:
        if self._reap is None or time.monotonic() < self._next_reap:
            return
        self._next_reap = time.monotonic() + self._reap_interval
        try:
            self._reap()
        except Exception:  # the loop must survive a bad reaper pass too
            log.exception("reaper pass failed")


def build_dispatch_thread(registry: Any) -> DispatchThread:
    """Wire the loop to the registry's queue, lease and store (remote execution)."""
    from am_dev_agent.adapters.dispatch.factory import build_dispatcher
    from am_dev_agent.adapters.dispatch.remote_config import check_remote_config
    from am_dev_agent.adapters.repo_source.factory import build_repo_source
    from am_dev_agent.features.coordination.dispatch_loop import run_once
    from am_dev_agent.features.coordination.reaper import reap_once

    check_remote_config()
    dispatcher = build_dispatcher(runtime=registry.runtime)
    repo_source = build_repo_source()
    attempts: dict[str, int] = {}  # failed launches per session, across passes

    def tick() -> int:
        return run_once(
            registry.spawn_queue,
            registry.lease,
            registry.store,
            dispatcher,
            repo_source,
            attempts=attempts,
            guardrails=registry.guardrails,
        )

    def reap() -> list[str]:
        return reap_once(
            registry.store, registry.lease, registry, max_resumes=config.max_auto_resumes()
        )

    return DispatchThread(tick, reap=reap)

