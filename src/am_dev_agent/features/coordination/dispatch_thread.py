"""Background thread that runs dispatch passes every DEV_AGENT_DISPATCH_INTERVAL_SEC.

Started by the app only when DEV_AGENT_EXECUTION=remote; stop() ends it promptly.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from am_dev_agent.shared.config import dispatch_interval_sec
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("dispatch.thread")


class DispatchThread:
    def __init__(self, tick: Callable[[], int], *, interval_sec: float | None = None) -> None:
        self._tick = tick
        self._interval = interval_sec if interval_sec is not None else dispatch_interval_sec()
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
            self._stop.wait(self._interval)


def build_dispatch_thread(registry: Any) -> DispatchThread:
    """Wire the loop to the registry's queue, lease and store (remote execution)."""
    from am_dev_agent.adapters.dispatch.factory import build_dispatcher
    from am_dev_agent.adapters.dispatch.remote_config import check_remote_config
    from am_dev_agent.adapters.repo_source.factory import build_repo_source
    from am_dev_agent.features.coordination.dispatch_loop import run_once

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
        )

    return DispatchThread(tick)
