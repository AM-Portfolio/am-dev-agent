"""Build the spawn queue from DEV_AGENT_QUEUE (memory | redis)."""

from __future__ import annotations

from am_dev_agent.adapters.queue.global_queue import GlobalSpawnQueue
from am_dev_agent.adapters.queue.port import SpawnQueuePort
from am_dev_agent.shared.config import queue_mode

_QUEUE_TIMEOUT_SEC = 2.0  # a Redis outage must surface in seconds, not hang a request


def build_spawn_queue() -> SpawnQueuePort:
    if queue_mode() == "redis":
        from am_dev_agent.adapters.queue.redis_queue import RedisSpawnQueue
        from am_dev_agent.shared.redis_client import redis_client

        client = redis_client(
            connect_timeout=_QUEUE_TIMEOUT_SEC, socket_timeout=_QUEUE_TIMEOUT_SEC
        )
        return RedisSpawnQueue(client)
    return GlobalSpawnQueue()
