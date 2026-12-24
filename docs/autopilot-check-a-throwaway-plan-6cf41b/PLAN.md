# PLAN — `autopilot-check-a-throwaway-plan-6cf41b`

> Throwaway Autopilot check. Plan only: no README or code change until a person approves this design.

| Field | Value |
|-------|--------|
| Kind | `feature` (documentation only) |
| Slug | `autopilot-check-a-throwaway-plan-6cf41b` |
| Lead repo | `am-dev-agent` |
| Other repos | none |
| Target env | n/a (nothing to deploy) |
| Branch | `feature/autopilot-check-a-throwaway-plan-6cf41b` |
| Delivery rating | `9/10` |
| Design rating | `8/10` |
| Scorecard overall | `8.8/10` |
| Agent satisfied | `no` (see Adversarial review) |

## Goal

Add one line about Langfuse tracing to `README.md`.

## Source plan (pointer)

| Field | Value |
|-------|--------|
| Origin | `none` (task text in chat) |
| Pointer | pasted in chat |
| Summary | One README line; subject is Langfuse tracing; plan only |
| Catalog | domain and repo `am-dev-agent` (`domains.md`, `repos.md`) |
| Context files | `README.md`, `.am.yaml`, `docs/AI.md`: FastAPI coding-agent orchestrator; Jarvis (`am-asrax-ai`) is the dashboard/BFF; local setup is under `## Local` |
| Analysis source | `am-dev-agent`: `local` |
| Coverage | n/a (no source plan) |
| AM gaps | none beyond this pack |

## Section choice

Asked: "Which README section?" (`Setup` / `Testing`). No answer is recorded here, so this plan **assumes the recommended option, `Setup`**.

The README has no heading called "Setup". Its setup section is `## Local`, which also holds the environment variables. The line goes there.

## Current system (verified)

- The only Langfuse reference in this repo is a text block added to each session's context seed: `src/am_dev_agent/adapters/research_cache/seeder.py:175-179`. It says "Langfuse traces: Jarvis LangfusePort (session start/cache hit emitted as session logs; prompt keys stay catalog-side)."
- A case-insensitive search of the repo for `langfuse` finds no SDK dependency, no `LANGFUSE_*` variable in code, `.env.example` or `helm/`, and no trace call.
- **Not verified:** that `LangfusePort` exists in `am-asrax-ai` and records these sessions. That repo is not checked out and could not be read from this session (no `gh`; MCP Hub not authorized).

## Approaches

| Option | Trade-off |
|--------|-----------|
| **A (picked): say what this repo does, and name where the seed points** | Accurate from this repo alone; does not promise that Jarvis traces anything |
| B: "Traces are sent to Langfuse by Jarvis" | Shorter, but states unverified behavior as fact |
| C: list `LANGFUSE_*` variables | Wrong: this service reads none |

## Design

In `README.md`, under `## Local`, add this paragraph after the line that starts `**No databases.**`, with one blank line between them:

```markdown
**Tracing:** am-dev-agent sends nothing to Langfuse itself and needs no `LANGFUSE_*` settings; its session context seed points to `LangfusePort` in Jarvis (`am-asrax-ai`) for traces.
```

## World-class feature map

- **P0:** the one README line.
- **P1:** confirm the Jarvis side and link its tracing docs.
- **P2:** tracing emitted by am-dev-agent itself (separate feature, not proposed here).

## Not applicable to a docs line

First-run UX, latency and consistency, identity and ownership, state and money, isolation, deploy, Postman: **N/A**. No runtime behavior changes.

## Corner-case matrix

| Case | Trigger | Expected | Covered by |
|------|---------|----------|------------|
| Reader looks for Langfuse keys | Local setup | Line says none are needed here | Wording check (TODO 1) |
| Line added twice | Resumed session | Exactly one `**Tracing:**` paragraph | `grep -c` returns 1 |
| Langfuse code added before implementation | Branch moved on | Line is rechecked, not pasted blindly | Search in TODO 1 |

## Out of scope

- Code, config, Helm, the context seed text, and `am-asrax-ai`.

## Open questions

- decided: section is `## Local` (the "Setup" option).

## UI previews (modern-ui)

- Consent: `not-requested`
- Previews: `n/a — not requested`

## Test Plan

No API changes, so no Postman rows. The checks are the two commands in `TODO.md`.

## Agent scorecard

| Dimension | Score /10 | Evidence or gap |
|-----------|-----------|-----------------|
| Product / features | 9 | One line, scope matches the ask |
| Architecture / design | 7 | No `architecture.drawio`: this stage asked for PLAN and TODO only |
| Data / identity / contracts | 9 | No contract changes |
| State / money / consistency | 9 | N/A |
| Reliability / failure | 9 | N/A |
| Security / authz | 9 | No secrets or hosts in the line |
| Observability | 8.5 | Jarvis side not verified |
| Testability | 9 | Two exact checks |
| Operability / rollout | 9 | Docs only |
| TODO / implementability | 9.5 | Exact text and location given |
| **Overall (mean)** | **8.8** | |

## Adversarial review

| Severity | Finding |
|----------|---------|
| Minor | Jarvis `LangfusePort` not verified; the wording only says where the seed points |
| Minor | No draw.io, so the am-requirement score gate is not met |
| Nit | "Setup" is mapped to `## Local` |

- Blocker/Major count: 0
- Agent satisfied stays `no`: the scores are below the gate. A diagram would add nothing to a one-line docs change, so a person can approve the design as it stands.
