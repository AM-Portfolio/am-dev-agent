import pytest

from am_dev_agent.shared import config

_VARS = [
    "DEV_AGENT_REDIS_URL", "DEV_AGENT_REDIS_HOST", "DEV_AGENT_REDIS_PORT",
    "DEV_AGENT_REDIS_PASSWORD", "DEV_AGENT_REDIS_DB", "DEV_AGENT_EVENT_LOG",
    "DEV_AGENT_QUEUE", "DEV_AGENT_LEASE", "DEV_AGENT_EXECUTION",
    "DEV_AGENT_LEASE_TTL_SEC", "DEV_AGENT_MAX_AUTO_RESUMES", "DEV_AGENT_PG_URL",
]


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in _VARS:
        monkeypatch.delenv(name, raising=False)


def test_defaults():
    assert config.event_log_mode() == "fs"
    assert config.queue_mode() == "memory"
    assert config.lease_mode() == "memory"
    assert config.execution_mode() == "inprocess"
    assert config.lease_ttl_sec() == 60
    assert config.max_auto_resumes() == 2
    assert not hasattr(config, "auto_resume_max")  # DEV_AGENT_AUTO_RESUME_MAX was removed
    assert config.pg_url() == ""
    assert config.redis_url() == ""


def test_unknown_values_fall_back(monkeypatch):
    monkeypatch.setenv("DEV_AGENT_QUEUE", "kafka")
    monkeypatch.setenv("DEV_AGENT_LEASE_TTL_SEC", "abc")
    assert config.queue_mode() == "memory"
    assert config.lease_ttl_sec() == 60


def test_lease_ttl_minimum(monkeypatch):
    monkeypatch.setenv("DEV_AGENT_LEASE_TTL_SEC", "1")
    assert config.lease_ttl_sec() == 5


def test_redis_url_built_from_parts(monkeypatch):
    monkeypatch.setenv("DEV_AGENT_REDIS_HOST", "redis.svc")
    monkeypatch.setenv("DEV_AGENT_REDIS_PASSWORD", "p@ss/w:rd")
    assert config.redis_url() == "redis://:p%40ss%2Fw%3Ard@redis.svc:6379/5"
    monkeypatch.setenv("DEV_AGENT_REDIS_PORT", "6380")
    monkeypatch.setenv("DEV_AGENT_REDIS_DB", "2")
    assert config.redis_url() == "redis://:p%40ss%2Fw%3Ard@redis.svc:6380/2"


def test_redis_url_direct_wins(monkeypatch):
    monkeypatch.setenv("DEV_AGENT_REDIS_URL", "redis://x:1/0")
    monkeypatch.setenv("DEV_AGENT_REDIS_HOST", "other")
    assert config.redis_url() == "redis://x:1/0"
