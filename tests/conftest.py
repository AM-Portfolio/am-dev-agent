"""Shared fixtures for tests that need the throwaway Postgres / Redis containers.

They skip when DEV_AGENT_TEST_PG_URL / DEV_AGENT_TEST_REDIS_URL are unset, and reset
state (schema dev_agent / flushdb) before each test so tests stay independent.
Lives at tests/ so both tests/shared and tests/contracts can use them.
"""

from __future__ import annotations

import os

import pytest

from store_guards import check_pg_test_url, check_redis_test_url


@pytest.fixture(autouse=True)
def _default_guardrails_for_legacy_tests(monkeypatch):
    """Legacy unit tests omit priority and create >10 sessions; test_guardrails_controls unsets these."""
    monkeypatch.setenv("DEV_AGENT_MIN_PRIORITY", "0")
    monkeypatch.setenv("DEV_AGENT_MAX_DAILY_FEATURES", "0")
    # CI has no skills installed; test_skill_gate turns the gate on.
    monkeypatch.setenv("DEV_AGENT_SKILL_GATE", "0")
    # A machine with Langfuse set up must not receive traces from test runs.
    for name in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def pg_pool_fixture(monkeypatch):
    url = os.environ.get("DEV_AGENT_TEST_PG_URL", "").strip()
    if not url:
        pytest.skip("DEV_AGENT_TEST_PG_URL not set")
    check_pg_test_url(url)  # destructive: database name must contain "test"
    from am_dev_agent.shared import pg

    monkeypatch.setenv("DEV_AGENT_PG_URL", url)
    pool = pg.pg_pool()
    with pool.connection() as conn:
        conn.execute("drop schema if exists dev_agent cascade")
        conn.execute("create schema dev_agent")
    try:
        yield pool
    finally:
        pool.close()


@pytest.fixture
def redis_fixture():
    url = os.environ.get("DEV_AGENT_TEST_REDIS_URL", "").strip()
    if not url:
        pytest.skip("DEV_AGENT_TEST_REDIS_URL not set")
    check_redis_test_url(url)  # destructive (flushdb): host must be loopback
    import redis

    client = redis.Redis.from_url(url, decode_responses=True)
    client.flushdb()
    try:
        yield client
    finally:
        client.flushdb()
        client.close()
