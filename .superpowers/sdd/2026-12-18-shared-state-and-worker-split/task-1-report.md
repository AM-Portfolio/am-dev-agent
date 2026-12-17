# Task 1 report: shared-store plumbing and contract-test harness

Status: DONE_WITH_CONCERNS

## Files
- Created: src/am_dev_agent/shared/{pg,redis_client,migrate}.py, migrations/001_init.sql, tests/conftest.py, tests/contracts/conftest.py, tests/shared/test_migrate.py, tests/shared/test_shared_store_config.py
- Modified: pyproject.toml (extras pg, redis, k8s), src/am_dev_agent/shared/config.py (accessors)

## TDD evidence
- RED: `pytest tests/shared/test_migrate.py` with test env set -> `ModuleNotFoundError: No module named 'am_dev_agent.shared.migrate'`, collection error.
- GREEN: same command -> `1 passed`.
- Full suite, test PG+Redis env set: `82 passed`.
- Full suite, env unset: `81 passed, 1 skipped` (test_migrate skips, nothing fails).

## Design notes
- pg_pool() sets `options=-c search_path=dev_agent` and autocommit on each connection; pool opened with wait.
- migrate() bootstraps schema + schema_migrations, then applies each unapplied file in its own transaction and records it; returns count.
- Config: pg_url (DEV_AGENT_PG_URL), redis_url (URL, else HOST/PORT 6379/PASSWORD url-encoded/DB 5; "" when no host), modes with default fallback, lease_ttl_sec min 5 (DEV_AGENT_LEASE_TTL_SEC), auto_resume_max default 3 (DEV_AGENT_AUTO_RESUME_MAX). Env var names for PG URL, TTL and resume max were my choice.
- KEY_PREFIX = "dev-agent:" in redis_client.py.

## Concerns
1. Fixtures pg_pool_fixture / redis_fixture are in tests/conftest.py, not tests/contracts/conftest.py, because tests/shared/test_migrate.py (required location) could not see fixtures from tests/contracts. tests/contracts/conftest.py is a docstring-only stub.
2. Dockerfile copies only pyproject.toml, README.md, src/; migrations/ is not in the image. migrate() reads repo_root()/migrations, so a later task must add `COPY migrations/ migrations/`.
3. Pool fixture drops/recreates schema dev_agent, so tests relying on tables must call migrate() first.
