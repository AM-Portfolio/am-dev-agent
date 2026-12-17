from __future__ import annotations

import time

import pytest

from am_dev_agent.adapters.research_cache.filesystem import FilesystemResearchCache
from am_dev_agent.adapters.research_cache.seeder import SessionContextSeeder


def test_put_get_hit_and_ttl(tmp_path) -> None:
    cache = FilesystemResearchCache(root=tmp_path, default_ttl=2)
    cache.put(
        repo="am-dev-agent",
        kind="analysis",
        query="  Fix Overlap  ",
        body="overlap classes: soft|hard",
    )
    hit = cache.get(repo="am-dev-agent", kind="analysis", query="fix overlap")
    assert hit is not None
    assert "overlap classes" in hit.body

    expired = FilesystemResearchCache(root=tmp_path, default_ttl=1)
    expired.put(
        repo="am-dev-agent",
        kind="search",
        query="ttl",
        body="old",
        ttl_sec=1,
    )
    time.sleep(1.1)
    assert expired.get(repo="am-dev-agent", kind="search", query="ttl") is None


def test_invalidate_by_repo(tmp_path) -> None:
    cache = FilesystemResearchCache(root=tmp_path)
    cache.put(repo="a", kind="search", query="q1", body="one")
    cache.put(repo="b", kind="search", query="q2", body="two")
    assert cache.invalidate(repo="a") == 1
    assert cache.get(repo="a", kind="search", query="q1") is None
    assert cache.get(repo="b", kind="search", query="q2") is not None


def test_seeder_reuses_cache_skips_chat(tmp_path) -> None:
    cache = FilesystemResearchCache(root=tmp_path)
    cache.put(
        repo="am-dev-agent",
        kind="gitnexus",
        query="where is MergeManager",
        body="defined in adapters/merge/manager.py",
    )

    def boom(**_kwargs):
        raise AssertionError("chat memory should not run when disabled")

    seeder = SessionContextSeeder(
        cache, chat_memory=False, chat_memory_runner=boom
    )
    seed = seeder.seed(repo="am-dev-agent", task="where is MergeManager")
    assert any(h.startswith("gitnexus:") for h in seed.cache_hits)
    assert "adapters/merge/manager.py" in seed.context_seed
    assert "cache_miss:analysis" in seed.notes


def test_seeder_fetches_and_stores_chat_memory(tmp_path) -> None:
    cache = FilesystemResearchCache(root=tmp_path)

    def fake_chat(*, task: str, max_tokens: int) -> str:
        return f"prior decision for {task[:20]} (max={max_tokens})"

    seeder = SessionContextSeeder(
        cache, chat_memory=True, chat_memory_runner=fake_chat
    )
    first = seeder.seed(repo="r1", task="implement cache")
    assert "chat_memory:fetched" in first.notes
    assert "prior decision" in first.context_seed

    second = SessionContextSeeder(
        cache,
        chat_memory=True,
        chat_memory_runner=lambda **_: (_ for _ in ()).throw(
            AssertionError("should use cache")
        ),
    ).seed(repo="r1", task="implement cache")
    assert any(n.startswith("cache_hit:chat_memory") for n in second.notes)


def test_unsupported_kind(tmp_path) -> None:
    cache = FilesystemResearchCache(root=tmp_path)
    with pytest.raises(ValueError):
        cache.put(repo="r", kind="other", query="q", body="x")
