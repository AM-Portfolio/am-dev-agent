# ADR-001: Repository coordination and human-only merge

## Status

Accepted — 2026-12-17

## Context

Multiple coding sessions (Codex, Claude Code, …) may target the same AM repo. Sharing one working directory causes overwrites. Blind merges after Task 1 completes while Task 2 still runs can break shared APIs.

## Decision

- **SoT:** `am-dev-agent` owns worktrees, soft repo leases, change tracking, merge queue, and Temporal coordination (in-process when `DEV_AGENT_TEMPORAL_ENABLED=0`).
- **Isolation:** one Git worktree + `agent/*` branch per session. Never share a working directory.
- **Overlap:** classify `independent | soft_overlap | hard_conflict` from files, symbols, and contract path hints.
- **Merge:** agents open PRs to `develop` only; **humans merge**. Never `gh pr merge` from the agent.
- **T1 done / T2 running:** do not cancel T2. If conflicting, set `rebase_required` and rebase after human merge of T1.
- **Jarvis:** BFF + ownership UI only.

## Consequences

- Workspace clones live under `DEV_AGENT_WORKSPACE_ROOT/<repo>` (not the whole `am-repos` tree).
- Redis lease / full Temporal worker SDK wiring can replace in-memory / in-process adapters later without changing HTTP shapes.
