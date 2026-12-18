"""Redis spawn queue shared by every API replica and worker; see redis_scripts for the keys."""

from __future__ import annotations

from typing import Any, Callable

from am_dev_agent.adapters.queue.global_queue import QueueItem
from am_dev_agent.adapters.queue.redis_scripts import (
    ADMIT, CLAIM, CONTAINS, COUNTS, DONE, MARK_RUNNING, RENEW,
)
from am_dev_agent.shared.config import global_parallel_max, lease_ttl_sec, queue_max
from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.shared.logging_setup import get_logger
from am_dev_agent.shared.redis_client import KEY_PREFIX

log = get_logger("queue.redis")

_WAITING = f"{KEY_PREFIX}queue:waiting"
_RUNNING = f"{KEY_PREFIX}queue:running"
_SCAN = 50  # candidates examined per dequeue_ready call
_TTL_FACTOR = 3  # a running slot outlives 3 missed lease renewals


def _item_key(session_id: str) -> str:
    return f"{KEY_PREFIX}queue:item:{session_id}"


def _to_item(session_id: str, row) -> QueueItem:
    return QueueItem(
        session_id=session_id,
        repo=row[1] or None,
        priority=int(row[2]),
        enqueued_at=float(row[3]),
    )


class RedisSpawnQueue:
    def __init__(
        self,
        client,
        *,
        max_parallel: int | None = None,
        max_depth: int | None = None,
        ttl_sec: int | None = None,
    ):
        import redis

        self._errors = redis.exceptions.RedisError
        self._client = client
        self._max_parallel = max_parallel
        self._max_depth = max_depth
        self._ttl = ttl_sec if ttl_sec is not None else lease_ttl_sec() * _TTL_FACTOR
        self._admit = client.register_script(ADMIT)
        self._claim = client.register_script(CLAIM)
        self._mark_running = client.register_script(MARK_RUNNING)
        self._done = client.register_script(DONE)
        self._renew = client.register_script(RENEW)
        self._counts = client.register_script(COUNTS)
        self._contains = client.register_script(CONTAINS)

    def _cap(self) -> int:
        return self._max_parallel if self._max_parallel is not None else global_parallel_max()

    def _depth(self) -> int:
        return self._max_depth if self._max_depth is not None else queue_max()

    def admit(
        self, session_id: str, *, repo: str | None = None, priority: int = 0
    ) -> QueueItem:
        # Fail closed: a Redis error propagates, so nothing is admitted unrecorded.
        row = self._admit(
            keys=[_WAITING, _RUNNING, _item_key(session_id)],
            args=[session_id, repo or "", priority, self._depth()],
        )
        if int(row[0]) == 0:
            raise BadRequestError(f"queue full ({self._depth()}) — retry later")
        log.info("queue admit session_id=%s repo=%s priority=%s", session_id, repo or "-", priority)
        return _to_item(session_id, row)

    def mark_running(self, session_id: str) -> None:
        try:
            self._mark_running(
                keys=[_WAITING, _RUNNING, _item_key(session_id)], args=[session_id, self._ttl],
            )
        except self._errors:
            log.warning("queue mark_running failed for %s", session_id)

    def mark_done(self, session_id: str) -> None:
        try:
            self._done(keys=[_WAITING, _RUNNING, _item_key(session_id)], args=[session_id])
        except self._errors:
            log.warning("queue mark_done failed for %s; its slot will expire", session_id)

    def renew_running(self, session_id: str) -> bool:
        try:
            return bool(self._renew(keys=[_WAITING, _RUNNING], args=[session_id, self._ttl]))
        except self._errors:
            log.warning("queue renew failed for %s", session_id)
            return False

    def contains(self, session_id: str) -> bool:
        # A Redis error propagates: "unknown" must never read as "absent".
        return bool(self._contains(keys=[_WAITING, _RUNNING], args=[session_id]))

    def dequeue_ready(self, *, repo_occupant_ok: Callable[[str], bool]) -> QueueItem | None:
        try:
            for session_id in self._client.zrange(_WAITING, 0, _SCAN - 1):
                repo = self._client.hget(_item_key(session_id), "repo")
                if repo and not repo_occupant_ok(repo):
                    continue  # stays waiting for a later call
                row = self._claim(
                    keys=[_WAITING, _RUNNING, _item_key(session_id)],
                    args=[session_id, self._ttl, self._cap()],
                )
                code = int(row[0])
                if code == 1:
                    log.info("queue dequeue session_id=%s repo=%s", session_id, repo or "-")
                    return _to_item(session_id, row)
                if code == 0:
                    return None  # global cap reached
            return None
        except self._errors:
            log.warning("queue dequeue failed; treating as empty")
            return None

    def stats(self) -> dict[str, Any]:
        try:
            queued, running = (int(n) for n in self._counts(keys=[_WAITING, _RUNNING]))
        except self._errors:
            log.warning("queue stats unavailable; reporting degraded")
            return self._stats(None, None) | {"error": True}
        return self._stats(queued, running)

    def _stats(self, queued: int | None, running: int | None) -> dict[str, Any]:
        eta_min = 0.0
        if queued is None:
            eta_min = None
        elif running or queued:
            eta_min = ((queued + running) / max(1, self._cap())) * 15.0
        return {
            "queued": queued,
            "running": running,
            "globalParallelMax": self._cap(),
            "queueMax": self._depth(),
            "etaMinutes": None if eta_min is None else round(eta_min, 1),
            "diskOk": None,  # the disk watermark is checked by the worker, not the queue
        }
