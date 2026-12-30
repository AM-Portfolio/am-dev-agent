"""Postgres connection pool (optional extra: pip install .[pg])."""

from __future__ import annotations

import threading

from am_dev_agent.shared.config import pg_connect_timeout_sec, pg_statement_timeout_ms, pg_url

SCHEMA = "dev_agent"

_pools: dict = {}
_pools_lock = threading.Lock()


def pg_pool():
    """The process's one pool per database URL; unqualified names resolve in schema dev_agent.

    Every store shares it, so a process needs one free connection to start, not one per store.
    """
    from psycopg_pool import ConnectionPool

    url = pg_url()
    if not url:
        raise RuntimeError("DEV_AGENT_PG_URL is not set")
    with _pools_lock:
        pool = _pools.get(url)
        if pool is None or pool.closed:
            pool = _pools[url] = _open(ConnectionPool, url)
        return pool


def _open(pool_class, url: str):
    pool = pool_class(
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
