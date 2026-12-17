"""Remote execution needs state that API replicas and worker pods share; refuse otherwise.

With a memory queue or lease, workers could never renew or free their slots; with a
local store or event log, the API could never see what a worker did.
"""

from __future__ import annotations

from am_dev_agent.shared.config import (
    event_log_mode,
    execution_mode,
    lease_mode,
    queue_mode,
    session_store_mode,
    worker_image,
)


class RemoteConfigError(RuntimeError):
    """DEV_AGENT_EXECUTION=remote with a setting that cannot work across pods."""


def check_remote_config() -> None:
    """No-op unless DEV_AGENT_EXECUTION=remote; then every problem is listed at once."""
    if execution_mode() != "remote":
        return
    required = (
        ("DEV_AGENT_QUEUE", queue_mode(), "redis"),
        ("DEV_AGENT_LEASE", lease_mode(), "redis"),
        ("DEV_AGENT_SESSION_STORE", session_store_mode(), "pg"),
        ("DEV_AGENT_EVENT_LOG", event_log_mode(), "pg"),
    )
    problems = [
        f"{name}={actual} (set {name}={want})"
        for name, actual, want in required
        if actual != want
    ]
    if not worker_image():
        problems.append("DEV_AGENT_WORKER_IMAGE is empty (set it to the worker image)")
    if problems:
        raise RemoteConfigError(
            "DEV_AGENT_EXECUTION=remote needs shared state: " + "; ".join(problems)
        )
