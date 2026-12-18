"""Build the work item store from DEV_AGENT_WORK_STORE (memory | pg).

Unset: pg when DEV_AGENT_SESSION_STORE is pg, else memory (see config.work_store_mode).
"""

from __future__ import annotations

from am_dev_agent.adapters.work_store.memory import MemoryWorkItemStore
from am_dev_agent.adapters.work_store.port import WorkItemStorePort
from am_dev_agent.shared.config import work_store_mode


def build_work_store() -> WorkItemStorePort:
    if work_store_mode() == "pg":
        from am_dev_agent.adapters.work_store.pg import PgWorkItemStore
        from am_dev_agent.shared.pg import pg_pool

        return PgWorkItemStore(pg_pool())
    return MemoryWorkItemStore()
