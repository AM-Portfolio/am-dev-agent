"""Postgres connection pool (optional extra: pip install .[pg])."""

from __future__ import annotations

from am_dev_agent.shared.config import pg_connect_timeout_sec, pg_statement_timeout_ms, pg_url

SCHEMA = "dev_agent"


def pg_pool():
    """Open a pool whose connections resolve unqualified names in schema dev_agent."""
    from psycopg_pool import ConnectionPool

    url = pg_url()
    if not url:
        raise RuntimeError("DEV_AGENT_PG_URL is not set")
    pool = ConnectionPool(
        url,
        min_size=1,
        max_size=10,
        kwargs={
            "options": f"-c search_path={SCHEMA} -c statement_timeout={pg_statement_timeout_ms()}",
            "autocommit": True,
            # A half-open connection must fail in seconds, not hang a heartbeat or a write.
            "connect_timeout": pg_connect_timeout_sec(),
            "keepalives": 1,
            "keepalives_idle": 30,
            "keepalives_interval": 10,
            "keepalives_count": 3,
        },
        open=False,
    )
    pool.open(wait=True, timeout=15)
    return pool
