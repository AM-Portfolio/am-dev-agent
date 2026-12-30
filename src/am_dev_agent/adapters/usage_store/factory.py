"""Usage is kept where work items are (DEV_AGENT_WORK_STORE)."""

from __future__ import annotations

from am_dev_agent.adapters.usage_store.memory import MemoryUsageStore
from am_dev_agent.adapters.usage_store.port import UsageStorePort
from am_dev_agent.shared.config import work_store_mode


def build_usage_store() -> UsageStorePort:
    if work_store_mode() == "pg":
        from am_dev_agent.adapters.usage_store.pg import PgUsageStore
        from am_dev_agent.shared.pg import pg_pool

        return PgUsageStore(pg_pool())
    return MemoryUsageStore()
