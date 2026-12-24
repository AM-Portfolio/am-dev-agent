"""Seed a coding session from research cache + optional Asrax chat memory."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any

from am_dev_agent.adapters.research_cache.filesystem import ResearchCache
from am_dev_agent.shared.config import (
    chat_memory_max_tokens,
    chat_memory_seed_enabled,
)
from am_dev_agent.adapters.session_policy.output_contract import contract_text
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("research_seed")


@dataclass(slots=True)
class SeedResult:
    context_seed: str
    cache_hits: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "contextSeed": self.context_seed,
            "cacheHits": list(self.cache_hits),
            "notes": list(self.notes),
        }


class SessionContextSeeder:
    """Build a stable context_seed block so provider prompt-cache prefixes stay steady."""

    def __init__(
        self,
        cache: ResearchCache,
        *,
        chat_memory: bool | None = None,
        chat_memory_runner: Any | None = None,
    ) -> None:
        self.cache = cache
        self.chat_memory = (
            chat_memory_seed_enabled() if chat_memory is None else chat_memory
        )
        self._chat_memory_runner = chat_memory_runner or _run_am_chat_context

    def seed(
        self,
        *,
        repo: str | None,
        task: str,
        skill_instruction: str | None = None,
        suggested_skills: list[str] | None = None,
        unavailable_skills: list[str] | None = None,
        phase: str | None = None,
        branch: str | None = None,
        slug: str | None = None,
        worktree_path: str | None = None,
    ) -> SeedResult:
        parts: list[str] = [
            "# AM dev-agent context seed (stable prefix — do not reshuffle)",
            f"repo: {repo or '(none)'}",
            f"task: {task.strip()}",
            "",
        ]
        if skill_instruction:
            parts.append("## Skill routing (mandatory)")
            parts.append(skill_instruction.rstrip())
            parts.append("")
        if phase:
            parts.append(f"## Phase\n{phase}")
            parts.append("")
        if branch or slug:
            parts.append("## Work")
            parts.append(f"slug: {slug or '-'}")
            parts.append(f"branch: {branch or '-'}")
            parts.append(
                "Work only on this branch in this worktree. If you are already in a linked "
                "worktree, do not create another (superpowers:using-git-worktrees step 0)."
            )
            parts.append("")
        if suggested_skills:
            parts.append("## suggestedSkills")
            parts.extend(f"- {s}" for s in suggested_skills)
            parts.append("")
        if unavailable_skills:
            parts.append("## unavailableSkills (report — do not pretend)")
            parts.extend(f"- {s}" for s in unavailable_skills)
            parts.append("")
        hits: list[str] = []
        notes: list[str] = []

        log.info(
            "seed begin repo=%s phase=%s skills=%s",
            repo or "-",
            phase or "-",
            len(suggested_skills or []),
        )
        for kind, label in (
            ("analysis", "Prior analysis"),
            ("search", "Prior search"),
            ("gitnexus", "GitNexus"),
        ):
            entry = self.cache.get(repo=repo, kind=kind, query=task)
            if entry is None:
                notes.append(f"cache_miss:{kind}")
                log.info("seed cache_miss kind=%s repo=%s", kind, repo or "-")
                continue
            hits.append(f"{kind}:{entry.key[:12]}")
            notes.append(f"cache_hit:{kind}")
            log.info(
                "seed cache_hit kind=%s key=%s repo=%s",
                kind,
                entry.key[:12],
                repo or "-",
            )
            parts.append(f"## {label}")
            parts.append(entry.body)
            parts.append("")

        if self.chat_memory:
            mem_entry = self.cache.get(repo=repo, kind="chat_memory", query=task)
            if mem_entry is not None:
                hits.append(f"chat_memory:{mem_entry.key[:12]}")
                notes.append("cache_hit:chat_memory")
                log.info(
                    "seed chat_memory=cache_hit key=%s repo=%s",
                    mem_entry.key[:12],
                    repo or "-",
                )
                parts.append("## Asrax chat memory")
                parts.append(mem_entry.body)
                parts.append("")
            else:
                snippet = self._chat_memory_runner(
                    task=task, max_tokens=chat_memory_max_tokens()
                )
                if snippet:
                    try:
                        stored = self.cache.put(
                            repo=repo,
                            kind="chat_memory",
                            query=task,
                            body=snippet,
                            meta={"source": "am chat context"},
                        )
                        hits.append(f"chat_memory:{stored.key[:12]}")
                        notes.append("chat_memory:fetched")
                        log.info(
                            "seed chat_memory=fetched chars=%s key=%s",
                            len(snippet),
                            stored.key[:12],
                        )
                    except ValueError:
                        notes.append("chat_memory:store_skipped")
                        log.warning("seed chat_memory=store_skipped")
                    parts.append("## Asrax chat memory")
                    parts.append(snippet)
                    parts.append("")
                else:
                    notes.append("chat_memory:empty_or_unavailable")
                    log.info("seed chat_memory=empty_or_unavailable")
        else:
            notes.append("chat_memory:disabled")
            log.info("seed chat_memory=disabled")

        contract = contract_text(phase, slug=slug, worktree_path=worktree_path)
        if contract:
            parts.append(contract.rstrip())
            parts.append("")
        parts.append(
            "## Observability\n"
            "Langfuse traces: Jarvis LangfusePort (session start/cache hit "
            "emitted as session logs; prompt keys stay catalog-side)."
        )
        seed = "\n".join(parts).strip() + "\n"
        log.info(
            "seed done repo=%s hits=%s notes=%s seed_chars=%s",
            repo or "-",
            hits,
            notes,
            len(seed),
        )
        return SeedResult(context_seed=seed, cache_hits=hits, notes=notes)


def _run_am_chat_context(*, task: str, max_tokens: int) -> str | None:
    am_bin = shutil.which("am")
    if not am_bin:
        return None
    try:
        proc = subprocess.run(
            [
                am_bin,
                "chat",
                "context",
                "--query",
                task[:500],
                "--max-tokens",
                str(max_tokens),
            ],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not out:
        return None
    # Cap stored size
    if len(out) > 12_000:
        out = out[:12_000] + "\n…(truncated)"
    return out
