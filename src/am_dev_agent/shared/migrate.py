"""Apply migrations/*.sql in name order, one transaction per file."""

from __future__ import annotations

from pathlib import Path

from am_dev_agent.shared.config import repo_root

_BOOTSTRAP = (
    "create schema if not exists dev_agent",
    "create table if not exists dev_agent.schema_migrations (name text primary key)",
)


def migrations_dir() -> Path:
    return repo_root() / "migrations"


def migrate(pool, directory: Path | None = None) -> int:
    """Run unapplied migrations and return how many were applied."""
    files = sorted((directory or migrations_dir()).glob("*.sql"))
    with pool.connection() as conn:
        for stmt in _BOOTSTRAP:
            conn.execute(stmt)
        applied = {r[0] for r in conn.execute("select name from dev_agent.schema_migrations")}
        count = 0
        for path in files:
            if path.name in applied:
                continue
            with conn.transaction():
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute(
                    "insert into dev_agent.schema_migrations (name) values (%s)", (path.name,)
                )
            count += 1
    return count
