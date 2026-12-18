"""Build session store from DEV_AGENT_SESSION_STORE (memory | fs | pg)."""

from __future__ import annotations

from am_dev_agent.adapters.session_store.memory import MemorySessionStore
from am_dev_agent.adapters.session_store.port import SessionStorePort
from am_dev_agent.shared.config import session_store_mode


def build_session_store() -> SessionStorePort:
    mode = session_store_mode()
    if mode == "pg":
        from am_dev_agent.adapters.session_store.pg import PgSessionStore
        from am_dev_agent.shared.pg import pg_pool

        return PgSessionStore(pg_pool())
    if mode == "fs":
        from am_dev_agent.adapters.session_store.filesystem import (
            FilesystemSessionStore,
        )

        return FilesystemSessionStore()
    return MemorySessionStore()
