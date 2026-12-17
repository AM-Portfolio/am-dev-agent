"""Soft per-repo lease — multiple sessions OK; tracks occupancy (Redis later)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Protocol

from am_dev_agent.shared.config import repo_parallel_max
from am_dev_agent.shared.errors import BadRequestError


@dataclass(slots=True)
class LeaseRecord:
    repo: str
    session_id: str
    acquired_at: float


class RepoLeasePort(Protocol):
    def acquire(self, repo: str, session_id: str) -> LeaseRecord: ...

    def release(self, repo: str, session_id: str) -> None: ...

    def occupants(self, repo: str) -> list[LeaseRecord]: ...

    def all_occupants(self) -> list[LeaseRecord]: ...


@dataclass
class MemoryRepoLease:
    _by_repo: dict[str, dict[str, LeaseRecord]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    max_parallel: int | None = None

    def acquire(self, repo: str, session_id: str) -> LeaseRecord:
        key = (repo or "").strip()
        if not key:
            raise BadRequestError("repo required for lease")
        cap = self.max_parallel if self.max_parallel is not None else repo_parallel_max()
        with self._lock:
            bucket = self._by_repo.setdefault(key, {})
            if session_id in bucket:
                return bucket[session_id]
            if len(bucket) >= cap:
                raise BadRequestError(
                    f"repo lease full for {key}: {len(bucket)}/{cap} sessions"
                )
            rec = LeaseRecord(repo=key, session_id=session_id, acquired_at=time.time())
            bucket[session_id] = rec
            return rec

    def release(self, repo: str, session_id: str) -> None:
        key = (repo or "").strip()
        with self._lock:
            bucket = self._by_repo.get(key)
            if not bucket:
                return
            bucket.pop(session_id, None)
            if not bucket:
                self._by_repo.pop(key, None)

    def occupants(self, repo: str) -> list[LeaseRecord]:
        key = (repo or "").strip()
        with self._lock:
            return list(self._by_repo.get(key, {}).values())

    def all_occupants(self) -> list[LeaseRecord]:
        with self._lock:
            out: list[LeaseRecord] = []
            for bucket in self._by_repo.values():
                out.extend(bucket.values())
            return out
