"""Build the dispatcher from DEV_AGENT_EXECUTION (inprocess | remote)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from am_dev_agent.adapters.dispatch.port import DispatcherPort
from am_dev_agent.shared.config import execution_mode


def build_dispatcher(
    *,
    runtime: Any = None,
    repo_source: Any = None,
    ops: Mapping[str, Callable[[str], None]] | None = None,
) -> DispatcherPort:
    if execution_mode() == "remote":
        from am_dev_agent.adapters.dispatch.k8s_job import K8sJobDispatcher

        return K8sJobDispatcher()
    from am_dev_agent.adapters.dispatch.inprocess import InProcessDispatcher

    if runtime is None:
        from am_dev_agent.adapters.coding.runtime import get_runtime

        runtime = get_runtime()
    return InProcessDispatcher(runtime=runtime, repo_source=repo_source, ops=ops)
