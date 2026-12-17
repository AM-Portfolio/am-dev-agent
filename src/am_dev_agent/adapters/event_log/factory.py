"""Pick the event log implementation from DEV_AGENT_EVENT_LOG."""

from __future__ import annotations

from am_dev_agent.adapters.event_log.port import EventLogPort
from am_dev_agent.shared.config import event_log_mode


def build_event_log() -> EventLogPort:
    if event_log_mode() == "pg":
        from am_dev_agent.adapters.event_log.pg import PgEventLog
        from am_dev_agent.shared.pg import pg_pool

        return PgEventLog(pg_pool())
    from am_dev_agent.adapters.event_log.file import FileEventLog

    return FileEventLog()
