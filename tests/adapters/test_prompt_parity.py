"""Prompt text must not change when it moves from Python into prompts/*.md."""

from __future__ import annotations

from pathlib import Path

from am_dev_agent.adapters.coding.base import CodingSession
from am_dev_agent.adapters.coding import checkpoint
from am_dev_agent.adapters.research_cache.filesystem import FilesystemResearchCache
from am_dev_agent.adapters.research_cache.seeder import SessionContextSeeder
from am_dev_agent.adapters.session_policy import output_contract
from am_dev_agent.adapters.session_policy.skill_router import SKILL_ROUTING_INSTRUCTION

_SKILL_ROUTING = """Before planning or executing any engineering task:

1. Inspect available Skills.
2. Identify Skills relevant to the task.
3. Read and follow their instructions.
4. If multiple Skills apply, combine their workflows.
5. Do not skip a relevant Skill just because the task description is short.
6. Do not load unrelated Skills.
7. If a required Skill is unavailable, report it rather than pretending to use it.

Use the suggestedSkills list for this session as the primary set; add others only when the query clearly needs them.
"""

_PLAN = """## Output contract (plan)
Follow the am-requirement skill. Work in this worktree on the branch above.
- Pack: docs/add-login/ with PLAN.md and TODO.md (templates from am-requirement).
- No pack yet for this slug: create it from the templates, once.
- Keep TODO.md checkboxes current as you go; resume from the first unchecked item.
- Do not implement code until the plan gate in the skill is met.
- Finish with exactly one line:
DEV_AGENT_RESULT: {"plan":{"packPath":"docs/add-login","files":["PLAN.md","TODO.md"],"todo":[{"text":"...","done":false}],"scores":{"delivery":0,"design":0,"overall":0},"agentSatisfied":false}}
"""

_REVIEW_BODY = """## Output contract (review)
Follow the am-code-review skill on the diff of this branch against its base.
Report: Verdict (approve | approve-with-nits | request-changes), findings by severity
(Blocker, Major, Minor, Nit), Checked vs Not verified, test gaps.
Finish with exactly one line:
"""


def test_skill_routing_text_unchanged() -> None:
    assert SKILL_ROUTING_INSTRUCTION == _SKILL_ROUTING


def test_plan_contract_text_unchanged(tmp_path: Path) -> None:
    text = output_contract.contract_text("plan", slug="add-login", worktree_path=None)
    assert text == _PLAN


def test_review_contract_text_and_json_braces() -> None:
    text = output_contract.contract_text("review", slug=None, worktree_path=None)
    assert text is not None and text.startswith(_REVIEW_BODY)
    # JSON example must use single braces (the old text leaked doubled `{{`).
    assert 'DEV_AGENT_RESULT: {"review":{"verdict":"approve-with-nits"' in text
    assert "{{" not in text


def test_seed_work_and_observability_lines(tmp_path: Path) -> None:
    seeder = SessionContextSeeder(FilesystemResearchCache(root=tmp_path), chat_memory=False)
    seed = seeder.seed(
        repo=None, task="t", phase="plan", branch="feature/x", slug="x"
    ).context_seed
    assert (
        "Work only on this branch in this worktree. If you are already in a linked "
        "worktree, do not create another (superpowers:using-git-worktrees step 0)."
    ) in seed
    assert (
        "## Observability\nLangfuse traces: Jarvis LangfusePort (session start/cache hit "
        "emitted as session logs; prompt keys stay catalog-side)."
    ) in seed


def test_handoff_header_unchanged() -> None:
    session = CodingSession(
        id="code-h1", backend="codex", task="do it", status="paused", requester="t",
        created_at=1.0, updated_at=1.0, branch="feature/x",
    )
    brief = checkpoint.build_handoff(session, {"backend": "codex", "reason": "limit"})
    assert brief.startswith("## Resume: continue previous work, do not start over\n")
