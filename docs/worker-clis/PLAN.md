# PLAN: `worker-clis` (set up every coding CLI in dev)

| Field | Value |
|-------|-------|
| Kind | `feature` |
| Lead repo | `AM-Portfolio/am-dev-agent` |
| Target env | dev only |
| Branch | `feature/worker-cli-names` |
| Scorecard | not scored |

Status: **waiting for `design approved`**. The only code so far is the worker rename (63 related tests pass).

## Today (from the code on `master`)

- The worker image installs Claude Code `2.1.354` and Gemini CLI `0.1.9`.
- Only `claude-code`, `codex` and `antigravity` can be started (`runtime.py`, `_SPAWNABLE`); Codex is not installed.
- Codex is launched as `codex <task>`, which is the interactive form. Headless use is `codex exec`.
- Hermes and OpenHands are "service" backends with no address. Cursor has no adapter.
- **With the skill gate on, only Claude Code can run a gated stage.** Other CLIs are refused.
- Session jobs share one home volume, so every agent can read every CLI's login.
- The agent runs beside the worker's credentials under the same user (read from code, not tested).

## Phase 0: safety, before any new login

1. One home volume per CLI. A job mounts only its own.
2. Run the CLI as a different user from the worker, so it cannot read the worker's environment.
3. Keys made for this use, with a spending limit. Hub sign-in with a limited account.

## Phase 1: names and image

1. Ship the worker rename (`dev-agent-<cli>-<run>`).
2. Install pinned versions of each CLI in the worker image; upgrade Gemini CLI.
3. Make the backend list report what the workers have, not what the API pod has.

## Setup through amctl

`am ai sync` is the one way skills, rules and the MCP hub reach a CLI. No hand-written CLI config.

| CLI | amctl target | State in dev |
|-----|--------------|--------------|
| Claude Code | `claude` | synced by the login pod |
| Codex | `codex` | synced; CLI not installed |
| Gemini / Antigravity | `gemini`, `antigravity` | synced |
| Cursor | `cursor` | files linked; MCP entry not written, add `--ide cursor` |
| Hermes, OpenHands | none | add a target in amctl first |

Change: `deploy/dev-cli-worker.yaml` adds `--ide cursor`; with one home per CLI, sync runs once into each.
Each CLI still needs its own hub sign-in. After sync, check the CLI lists the skills and the hub.

## Phase 2: one CLI at a time

| Order | CLI | Headless command | Sign-in | Code needed |
|-------|-----|------------------|---------|-------------|
| 1 | Claude Code | `claude -p` (works) | existing login | hub sign-in only |
| 2 | Codex | `codex exec` | API key | launch command, image |
| 3 | Gemini / Antigravity | verify after upgrade | API key | image, flags |
| 4 | Cursor | `agent -p --trust --force` | `CURSOR_API_KEY` | new adapter, key kept in the CLI environment |
| 5 | Hermes | `hermes -z` | LiteLLM key | make it a CLI backend |
| 6 | OpenHands | `openhands --headless -t` | LiteLLM key | make it a CLI backend; its CLI repo says it is no longer maintained |

Keys come from Vault under `apps/data/dev/services/am-dev-agent` (names only; path not inspected).
Where a CLI accepts a custom model address, use LiteLLM instead of a vendor login.

A CLI counts as set up when: its unit tests pass, the backend list shows it available, and one
plan-only run in dev finishes with no file changed outside `docs/`.

## Skill gate for CLIs other than Claude Code (needs your choice)

| Option | Effect |
|--------|--------|
| A (recommended) | amctl installs the skills; the prompt names the required ones; record the run as "skills not proven" |
| B | Keep the gate as is: other CLIs run only ungated stages |
| C | Turn the gate off for chosen CLIs |

## Owner decisions (2026-12-25)

- Set up all six CLIs.
- The owner does every login and adds every key **after** all workers are set up.
  Until then a CLI counts as "installed, not signed in"; its plan-only run happens after sign-in.

## Out of scope

Preprod and prod. Jarvis chat channels.

## Open questions

1. Which keys do you have: OpenAI, Gemini, Cursor?
2. Skill gate: A, B or C?
3. Do you need Hermes and OpenHands, or are the first four enough?

## UI previews

`n/a`, not requested.
