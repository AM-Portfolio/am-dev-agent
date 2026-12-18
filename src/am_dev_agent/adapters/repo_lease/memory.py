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
    owner: str | None = None  # the run holding it (worker Job name); None = unowned


class RepoLeasePort(Protocol):
    """Leases are keyed by session; `owner` tells runs of one session apart.

    With an owner: acquire refuses a lease held by another owner, renew answers False
    and release does nothing for one. owner=None skips the check (callers that act for
    the session, not for one run).
    """

    def acquire(self, repo: str, session_id: str, owner: str | None = None) -> LeaseRecord: ...

    def release(self, repo: str, session_id: str, owner: str | None = None) -> None: ...

    def occupants(self, repo: str) -> list[LeaseRecord]: ...

    def all_occupants(self) -> list[LeaseRecord]: ...

    def renew(self, repo: str, session_id: str, owner: str | None = None) -> bool:
        """True when the session (and owner, if given) still holds a slot and it was extended."""
        ...


def lease_full_error(repo: str, held: int, cap: int) -> BadRequestError:
    return BadRequestError(f"repo lease full for {repo}: {held}/{cap} sessions")


def lease_owned_error(repo: str, session_id: str) -> BadRequestError:
    return BadRequestError(f"repo lease for {repo}/{session_id} is held by another run")


def owner_matches(held: str | None, owner: str | None) -> bool:
    """owner None never checks; an unowned lease accepts any owner."""
    return owner is None or held is None or held == owner


@dataclass
class MemoryRepoLease:
    _by_repo: dict[str, dict[str, LeaseRecord]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    max_parallel: int | None = None

    def acquire(self, repo: str, session_id: str, owner: str | None = None) -> LeaseRecord:
        key = (repo or "").strip()
        if not key:
            raise BadRequestError("repo required for lease")
        cap = self.max_parallel if self.max_parallel is not None else repo_parallel_max()
        with self._lock:
            bucket = self._by_repo.setdefault(key, {})
            if session_id in bucket:
                rec = bucket[session_id]
                if not owner_matches(rec.owner, owner):
                    raise lease_owned_error(key, session_id)
                if owner is not None:
                    rec.owner = owner
                return rec
            if len(bucket) >= cap:
                raise lease_full_error(key, len(bucket), cap)
            rec = LeaseRecord(
                repo=key, session_id=session_id, acquired_at=time.time(), owner=owner
            )
            bucket[session_id] = rec
            return rec

    def release(self, repo: str, session_id: str, owner: str | None = None) -> None:
        key = (repo or "").strip()
        with self._lock:
            bucket = self._by_repo.get(key)
            if not bucket:
                return
            rec = bucket.get(session_id)
            if rec is not None and not owner_matches(rec.owner, owner):
                return  # another run's lease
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

    def renew(self, repo: str, session_id: str, owner: str | None = None) -> bool:
        """No expiry in memory: renewed means the session (and owner) holds a slot."""
        with self._lock:
            rec = self._by_repo.get((repo or "").strip(), {}).get(session_id)
            return rec is not None and owner_matches(rec.owner, owner)
