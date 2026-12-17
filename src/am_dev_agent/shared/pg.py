"""Postgres connection pool (optional extra: pip install .[pg])."""

from __future__ import annotations

from am_dev_agent.shared.config import pg_url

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
        kwargs={"options": f"-c search_path={SCHEMA}", "autocommit": True},
        open=False,
    )
    pool.open(wait=True, timeout=15)
    return pool
