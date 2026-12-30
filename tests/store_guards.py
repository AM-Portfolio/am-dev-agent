"""Safety checks: fixtures drop schemas / flush DBs, so refuse non-test targets."""

from __future__ import annotations

from urllib.parse import urlparse

import pytest

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def check_pg_test_url(url: str) -> None:
    name = urlparse(url).path.lstrip("/")
    if "test" not in name:
        pytest.fail(f"refusing destructive fixture: database {name!r} does not contain 'test'")


def check_redis_test_url(url: str) -> None:
    host = urlparse(url).hostname or ""
    if host not in _LOOPBACK:
        pytest.fail(f"refusing destructive fixture: redis host {host!r} is not loopback")
