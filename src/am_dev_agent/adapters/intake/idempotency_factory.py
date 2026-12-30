"""Pick the idempotency store from DEV_AGENT_SESSION_STORE (pg -> Postgres, else file)."""

from __future__ import annotations

from am_dev_agent.adapters.intake.idempotency_port import IdempotencyPort
from am_dev_agent.shared.config import session_store_mode


def build_idempotency() -> IdempotencyPort:
    if session_store_mode() == "pg":
        from am_dev_agent.adapters.intake.idempotency_pg import PgIdempotencyStore
        from am_dev_agent.shared.pg import pg_pool

        return PgIdempotencyStore(pg_pool())
    from am_dev_agent.adapters.intake.idempotency import IdempotencyStore

    return IdempotencyStore()
