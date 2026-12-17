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

    def renew(self, repo: str, session_id: str) -> bool:
        """True when the session still holds a slot and its expiry was extended."""
        ...


def lease_full_error(repo: str, held: int, cap: int) -> BadRequestError:
    return BadRequestError(f"repo lease full for {repo}: {held}/{cap} sessions")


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
                raise lease_full_error(key, len(bucket), cap)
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

    def renew(self, repo: str, session_id: str) -> bool:
        """No expiry in memory: renewed means the session currently holds a slot."""
        with self._lock:
            return session_id in self._by_repo.get((repo or "").strip(), {})
