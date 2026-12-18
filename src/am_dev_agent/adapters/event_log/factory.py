"""Pick the event log and live-wakeup implementations from DEV_AGENT_EVENT_LOG."""

from __future__ import annotations

from am_dev_agent.adapters.event_log.live import LiveEvents, PollingLiveEvents
from am_dev_agent.adapters.event_log.port import EventLogPort
from am_dev_agent.shared.config import event_log_mode, redis_url


def build_live_events() -> LiveEvents:
    if event_log_mode() == "pg" and redis_url():
        from am_dev_agent.adapters.event_log.live import RedisLiveEvents

        return RedisLiveEvents()
    return PollingLiveEvents()


def build_event_log(live: LiveEvents | None = None) -> EventLogPort:
    if event_log_mode() == "pg":
        from am_dev_agent.adapters.event_log.pg import PgEventLog
        from am_dev_agent.shared.pg import pg_pool

        return PgEventLog(pg_pool(), live if live is not None else build_live_events())
    from am_dev_agent.adapters.event_log.file import FileEventLog

    return FileEventLog()
