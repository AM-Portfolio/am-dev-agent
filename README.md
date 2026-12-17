# am-dev-agent

Vertical-slice FastAPI service for AM **in-dev coding agents** + **repo coordination**.

- Owns CLI/service backends: Claude Code, Codex, Antigravity, OpenHands, Hermes
- Worktrees + soft repo leases + change overlap + Merge Manager (human merge only)
- **MCP Hub only** for coding CLI tools (no host launchers); secrets via **Vault** paths
- Operator MCP surface at `/mcp` (optional extra) — fourth ingress into WorkIntake
- Catalog sync: **skills + rules** only (`am ai sync` on laptops / bake for pods)
- **Jarvis** (`am-asrax-ai`) is the human dashboard/BFF — it does not own adapters

## Layout

See [docs/REPO_STRUCTURE.md](docs/REPO_STRUCTURE.md), [docs/AI.md](docs/AI.md), [docs/ADR-001-repo-coordination.md](docs/ADR-001-repo-coordination.md).

## Local

**No databases.** State is memory or filesystem (`DEV_AGENT_CACHE_DIR` / workspaces).

### Tier A — smoke (pytest + REST + `/mcp`)

```powershell
cd am-dev-agent
pip install -e ".[dev,mcp]"
$env:DEV_AGENT_BYPASS_AUTH = "1"
$env:DEV_AGENT_CODING_DRY_RUN = "1"
$env:DEV_AGENT_OPENHANDS_LOCAL = "1"
$env:DEV_AGENT_HERMES_LOCAL = "1"
$env:DEV_AGENT_WORKSPACE_ROOT = "$env:USERPROFILE\.asrax\dev-agent-workspaces"
# clone repos under that root, or set DEV_AGENT_WORKTREE_ENABLED=0 for synthetic paths
am-dev-agent
# → http://127.0.0.1:8095  (REST + /mcp when mcp extra installed)
pytest -q
```

No Anthropic/OpenAI keys, Claude/Codex CLIs, Temporal, or Hub required for Tier A.

### Tier B — real coding spawn

- `DEV_AGENT_CODING_DRY_RUN=0`
- `claude` and/or `codex` on PATH (only spawnable backends today); use each CLI’s own login
- Reachable Hub SSE: `DEV_AGENT_MCP_HUB_SSE` / `ASRAX_MCP_URL`
- Git clones under `DEV_AGENT_WORKSPACE_ROOT`

### Tier C — Temporal ingress

- Temporal at `DEV_AGENT_TEMPORAL_TARGET` (default `localhost:7233`)
- `pip install temporalio` + `DEV_AGENT_TEMPORAL_ENABLED=1`
- `python -m am_dev_agent.worker`

### Tier D — Jarvis UI

Jarvis proxy: set `DEV_AGENT_URL=http://127.0.0.1:8095` on jarvis-api.

## MCP (operator / agent ingress)

```powershell
pip install -e ".[mcp]"
# DEV_AGENT_MCP_ENABLED=1 (default) mounts FastMCP at /mcp
```

Tools: `dev_agent_health`, `dev_agent_list_backends`, `dev_agent_start_session`, `dev_agent_list_sessions`, `dev_agent_get_session`, `dev_agent_cancel_session`, `dev_agent_session_events`, `dev_agent_ownership`, `dev_agent_answer`.

Production: register as Hub upstream (`slug=am-dev-agent`, path `/mcp`, prefix `dev`, `auth_mode=forward_user_jwt`). Do **not** add a laptop host launcher. Local dig only: point a client at `http://127.0.0.1:8095/mcp`.
