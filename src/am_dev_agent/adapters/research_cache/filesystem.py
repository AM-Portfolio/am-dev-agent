"""TTL filesystem cache for search / gitnexus / analysis blobs."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from am_dev_agent.shared.config import cache_dir, cache_ttl_sec

_KINDS = frozenset({"search", "gitnexus", "analysis", "chat_memory"})


def normalize_query(query: str) -> str:
    return re.sub(r"\s+", " ", (query or "").strip().lower())


def cache_key(*, repo: str | None, kind: str, query: str) -> str:
    raw = f"{(repo or '').strip()}|{kind}|{normalize_query(query)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class CacheEntry:
    key: str
    kind: str
    repo: str | None
    query: str
    body: str
    created_at: float
    ttl_sec: int
    meta: dict[str, Any]

    @property
    def expired(self) -> bool:
        return time.time() > self.created_at + self.ttl_sec

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "repo": self.repo,
            "query": self.query,
            "body": self.body,
            "createdAt": self.created_at,
            "ttlSec": self.ttl_sec,
            "meta": dict(self.meta),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CacheEntry:
        return cls(
            key=str(data["key"]),
            kind=str(data["kind"]),
            repo=data.get("repo"),
            query=str(data.get("query") or ""),
            body=str(data.get("body") or ""),
            created_at=float(data.get("createdAt") or 0),
            ttl_sec=int(data.get("ttlSec") or cache_ttl_sec()),
            meta=dict(data.get("meta") or {}),
        )


class ResearchCache(Protocol):
    def get(
        self, *, repo: str | None, kind: str, query: str
    ) -> CacheEntry | None: ...

    def put(
        self,
        *,
        repo: str | None,
        kind: str,
        query: str,
        body: str,
        meta: dict[str, Any] | None = None,
        ttl_sec: int | None = None,
    ) -> CacheEntry: ...

    def invalidate(self, *, repo: str | None = None) -> int: ...


class FilesystemResearchCache:
    def __init__(self, root: Path | None = None, default_ttl: int | None = None) -> None:
        self.root = (root or cache_dir()).resolve()
        self.default_ttl = default_ttl if default_ttl is not None else cache_ttl_sec()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root / f"{key}.json"

    def get(
        self, *, repo: str | None, kind: str, query: str
    ) -> CacheEntry | None:
        kind_clean = (kind or "").strip().lower()
        if kind_clean not in _KINDS:
            return None
        key = cache_key(repo=repo, kind=kind_clean, query=query)
        path = self._path(key)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            entry = CacheEntry.from_dict(data)
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None
        if entry.expired:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return entry

    def put(
        self,
        *,
        repo: str | None,
        kind: str,
        query: str,
        body: str,
        meta: dict[str, Any] | None = None,
        ttl_sec: int | None = None,
    ) -> CacheEntry:
        kind_clean = (kind or "").strip().lower()
        if kind_clean not in _KINDS:
            raise ValueError(f"unsupported cache kind: {kind}")
        body_clean = (body or "").strip()
        if not body_clean:
            raise ValueError("body required")
        key = cache_key(repo=repo, kind=kind_clean, query=query)
        entry = CacheEntry(
            key=key,
            kind=kind_clean,
            repo=(repo or "").strip() or None,
            query=normalize_query(query),
            body=body_clean,
            created_at=time.time(),
            ttl_sec=ttl_sec if ttl_sec is not None else self.default_ttl,
            meta=dict(meta or {}),
        )
        path = self._path(key)
        path.write_text(
            json.dumps(entry.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return entry

    def invalidate(self, *, repo: str | None = None) -> int:
        removed = 0
        repo_norm = (repo or "").strip() or None
        if not self.root.is_dir():
            return 0
        for path in self.root.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                entry_repo = (data.get("repo") or "").strip() or None
            except (OSError, json.JSONDecodeError, TypeError):
                continue
            if repo_norm is None or entry_repo == repo_norm:
                try:
                    path.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    pass
        return removed
