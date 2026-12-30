"""Pick the checkpoint store from DEV_AGENT_SESSION_STORE (pg -> Postgres, else file)."""

from __future__ import annotations

from am_dev_agent.adapters.checkpoint_store.port import CheckpointStorePort
from am_dev_agent.shared.config import session_store_mode


def build_checkpoint_store() -> CheckpointStorePort:
    if session_store_mode() == "pg":
        from am_dev_agent.adapters.checkpoint_store.pg import PgCheckpointStore
        from am_dev_agent.shared.pg import pg_pool

        return PgCheckpointStore(pg_pool())
    from am_dev_agent.adapters.checkpoint_store.file import FileCheckpointStore

    return FileCheckpointStore()
