# AI guide — am-dev-agent

- SoT for coding engines **and** repo coordination (not Jarvis).
- Sync from amctl: **skills + rules only**. Tools: **MCP Hub only**. Secrets: **Vault**.
- Local first: `DEV_AGENT_CODING_DRY_RUN=1` (default). Temporal off by default (`DEV_AGENT_TEMPORAL_ENABLED=0` → in-process coordinator).
- Isolation: **one worktree per session** under `DEV_AGENT_WORKSPACE_ROOT/<repo>/wt-*`. Never share a working directory.
- Merge: **human-only** to `develop`. Merge Manager opens PRs; records human merge; marks peers `rebase_required` when overlapping.
- Forbidden: `host_launchers`, VPS `credentials.d` for agent runtime, host MCP matrix, agent auto-merge.
- Adapters: Claude Code, Codex, Antigravity, OpenHands, Hermes.
- Research cache: filesystem under `DEV_AGENT_CACHE_DIR` (default `~/.asrax/dev-agent/cache`), TTL `DEV_AGENT_CACHE_TTL_SEC` (24h). Kinds: `search` / `gitnexus` / `analysis` / `chat_memory`. Seeded into `contextSeed` on session start; record via `POST …/sessions/{id}/findings`; wipe via `POST …/cache/invalidate?repo=`.
- Chat memory seed: `DEV_AGENT_CHAT_MEMORY_SEED=1` (default) runs `am chat context` once on miss (read-only).
- Interaction policy (default `DEV_AGENT_AUTONOMY=recommend`): mid-session asks via `POST …/sessions/{id}/ask`. **analysis/implement/write/build/test** auto-pick recommended (no hang); **plan/review** pause as `waiting_for_user` until `POST …/answer` (or timeout → recommended). Merge stays human-only (Merge Manager).
- **Prompt text is in files**: `src/am_dev_agent/prompts/*.md` (skill routing, plan/review contracts, work rules, resume). Edit them there (or point `DEV_AGENT_PROMPTS_DIR` elsewhere). The first spawn sends `context_seed` + `## Task` + the task to the CLI; resumes send the resume brief only. Exact text: `GET …/sessions/{id}/prompt` (`sent:false` = preview, not spawned yet) and the `prompt_sent` event in `events.ndjson`.
- Skill routing: on start, query→`suggestedSkills` (phase packs + keyword map) filtered against live `~/.asrax/skills/*/SKILL.md` when present; unavailable listed honestly. Mandatory inspect/follow instruction injected into `contextSeed`.
- Spawn: `DEV_AGENT_CODING_DRY_RUN=0` runs Claude/Codex subprocess in the worktree; events → `DEV_AGENT_CACHE_DIR/sessions/{id}/events.ndjson`; `GET …/sessions/{id}/events` (+ `?stream=1` SSE). CLI lines `DEV_AGENT_ASK: {...}` bridge into `/ask`.
- Session store: `DEV_AGENT_SESSION_STORE=memory|fs` (fs survives restart under cache dir).
- Merge cleanup: `POST …/human-merged` deletes wt-* (verify branch on base or `confirmed=true`); cancel clears worktree path. Idle reclaim: `POST …/coordination/reclaim-worktrees`.
- Review gate: `POST …/sessions/{id}/review-complete` (optional check command) before merge queue.
- Scale: global FIFO + `DEV_AGENT_GLOBAL_PARALLEL_MAX` / `DEV_AGENT_QUEUE_MAX` / disk watermark; ownership returns `queue` + `admittedBySource` stats.
- **Multi-ingress work intake** (Temporal is not the only entry):
  - **API** — `POST /api/v1/dev-agent/sessions` (+ optional `Idempotency-Key`) via Jarvis/operators
  - **Webhook** — `POST /api/v1/dev-agent/webhooks/work` and `/webhooks/n8n` with `X-AM-Signature` = HMAC-SHA256(`DEV_AGENT_WEBHOOK_SECRET`, raw body); `idempotencyKey` required; `202` + sessionId
  - **Temporal** — `AcceptWorkActivity` → same `WorkIntake.accept`; worker: `python -m am_dev_agent.worker` when `DEV_AGENT_TEMPORAL_ENABLED=1`
  - **MCP** — FastMCP at `/mcp` (`pip install -e ".[mcp]"`, `DEV_AGENT_MCP_ENABLED=1`); tools `dev_agent_*` → `WorkRequest(source=mcp)` → same intake. Cursor reaches it via **MCP Hub** upstream (slug `am-dev-agent`, path `/mcp`, prefix `dev`, `forward_user_jwt`). Local dig only: `http://127.0.0.1:8095/mcp` — not a host launcher.
  - All four normalize to `WorkRequest` → `WorkIntake` → `start_session` / global FIFO / spawn
- **Local test matrix** (no Postgres / Redis / Kafka / Vault client):
  - **Tier A (smoke):** Python ≥3.11, `pip install -e ".[dev,mcp]"`, `DEV_AGENT_BYPASS_AUTH=1`, `DEV_AGENT_CODING_DRY_RUN=1` — no LLM keys, no CLIs, no Hub, no Temporal
  - **Tier B (real spawn):** dry-run off + `claude` and/or `codex` on PATH (CLI’s own auth) + Hub SSE + git worktrees under `DEV_AGENT_WORKSPACE_ROOT`
  - **Tier C (Temporal):** Temporal server + `temporalio` + `DEV_AGENT_TEMPORAL_ENABLED=1` + `python -m am_dev_agent.worker`
  - **Tier D (Jarvis):** jarvis-api with `DEV_AGENT_URL=http://127.0.0.1:8095`
- After catalog edits in amctl: `am ai sync`. After domain catalog edits: rebuild am-architecture repo-catalog graph.

## Local dig pilot (clean workspace + `.env` + Temporal + Hub + Jarvis)

Do **not** point coding sandboxes at the full personal `am-repos` tree. Use a separate empty pilot (e.g. `F:/am-repos/dev-agent-pilot`).

1. **Create pilot dirs** — `repos/` (workspace root), `.asrax/skills`, `.asrax/dev-agent/cache`. Seed a tiny clone under `repos/` (e.g. `spawn-smoke`). See pilot `README.md`.
2. **amctl feed (runtime)** — skills/rules/MCP catalog into the pilot home, not a hand-copy of `~/.asrax`:
   ```powershell
   $env:ASRAX_HOME = "F:\am-repos\dev-agent-pilot\.asrax"
   am ai sync
   ```
   (`ASRAX_HOME` is honored by sync.) Coding tools still go through **Hub SSE only**.
3. **`.env` SoT** — copy [`.env.example`](../.env.example) → `.env` (gitignored). `load_dotenv` runs at API/worker start and does not override already-set env. Key pilot values: `DEV_AGENT_WORKSPACE_ROOT`, `DEV_AGENT_SKILLS_ROOT`, `DEV_AGENT_CACHE_DIR`, `DEV_AGENT_MCP_HUB_SSE`, dig `DEV_AGENT_TEMPORAL_*`, `DEV_AGENT_AUTONOMY=recommend`.
4. **Install** — `pip install -e ".[dev,mcp,temporal]"` (or `pip install temporalio` alongside).
5. **Start am-dev-agent** — `python -m am_dev_agent.app` on `:8095`, then `python -m am_dev_agent.worker` when Temporal is enabled. Optional: `pwsh scripts/start-local.ps1`. If `Client.connect` stalls (TCP open but handshake hangs), the worker watchdog force-kills after `DEV_AGENT_TEMPORAL_CONNECT_TIMEOUT_SEC` (default 20) — API/Jarvis still work with in-process intake.
6. **Local file logs (optional)** — set `DEV_AGENT_FILE_LOG=1` (and optionally `DEV_AGENT_LOG_LEVEL=DEBUG`) in `.env`. Restart API/worker; process traces go to `logs/app.log` and `logs/worker.log` under the repo (or `DEV_AGENT_LOG_DIR`). Session NDJSON under cache is unchanged. Keep off for dig/prod.
   - **Dig trace = two files:** `logs/app.log` (process view) + `<DEV_AGENT_CACHE_DIR>/sessions/<id>/events.ndjson` (full session events, always written).
   - `app.log` tags: `research_seed` (cache/memory hits), `skill_router`, `git_worktree` (create/remove/rebase with repo_root, path, branch, base_sha), `change_tracker` / `merge` (change scan, enqueue, `github open_pr`, human-merged; agent never auto-merges), `coding.runtime` (spawn start with hub + events_path, `coding tool name=…`, truncated stdout, exit with `duration_sec`).
   - With FILE_LOG on, Claude runs with `--output-format stream-json --verbose` so tool calls are logged; set `DEV_AGENT_CLAUDE_STREAM_JSON=0` for plain text.
   - Sample: `spawn-smoke` repo, backend `claude-code`, task "add docs/PILOT_TRACE.md", then `POST …/merge/enqueue` for the session to see the PR-open line.
7. **Jarvis** — `am-asrax-ai/jarvis-api/.env.example` → `.env` (`JARVIS_DEV_BYPASS_AUTH=1`, `DEV_AGENT_URL=http://127.0.0.1:8095`, CORS for `:5173`). Start jarvis-api on `:8080`. jarvis-web: leave `VITE_JARVIS_API_BASE` empty; `npm run dev` on `:5173` proxies `/api` → `:8080`.
8. **Pilot task** — Chrome → jarvis-operator → **Dev Agents** → `claude-code`, repo under pilot `repos/`, **phase=`review`**, short review prompt → Ask bridge → answer → events until done.

GitOps dig/prod Applications stay out of scope until this local pilot is green.

## Branches, worktrees and plan/review results

- **One branch per piece of work.** `feature/<slug>` or `fix/<slug>` (fix when the task says fix/bug/debug/incident), worktree `<workspace>/<repo>/wt-<slug>`. The slug comes from the task, or pass `slug` on `POST /sessions`. No session id in the name.
- **Reuse, never duplicate.** `create` order: a worktree already holds the branch → reuse it (`worktree reuse` in `app.log`); branch exists without a worktree → attach one without `-b`; otherwise create both. A live session (`queued`/`running`/`waiting_for_user`) on the same repo+branch rejects a second start with its session id. Finished sessions hand the worktree on (plan → implement → review). Cancel and merge cleanup keep a worktree another live session uses. Branches are kept when a worktree is removed.
- **Plan and review share one result envelope** (`am-requirement` / `am-code-review` in amctl). The CLI ends with `DEV_AGENT_RESULT: {json}`; if missing, dev-agent rebuilds it from `docs/<slug>/PLAN.md` + `TODO.md` (plan) or the session log (review) with `source: "fallback"`. Read it at `GET /api/v1/dev-agent/sessions/{id}/result` or `session.result`; a `phase_result` event is written to `events.ndjson`.
- The seed adds an `## Output contract` block for `plan`/`review`. If `docs/<slug>/PLAN.md` already exists in the worktree it tells the agent to update that pack and its TODO in place.

## Stop, resume and switch agent

How a stopped, rate-limited or lost worker should resume, on the same or another CLI, pauses and resumes (`POST /sessions/{id}/resume`): see [RESUME.md](RESUME.md). Diagrams: am-architecture pack `am-dev-agent`.
