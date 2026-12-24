# PLAN — `plan-only-add-a-one-line-note-to-d8ec3a`

| Field | Value |
|-------|--------|
| Kind | `feature` (documentation only) |
| Slug | `plan-only-add-a-one-line-note-to-d8ec3a` |
| Lead repo | `am-dev-agent` |
| Other repos | none to edit; `am-asrax-ai` (Jarvis) to confirm the claim |
| Target env | n/a (no deploy) |
| Branch | `feature/plan-only-add-a-one-line-note-to-d8ec3a` |
| Delivery rating | 7/10 |
| Design rating | 6/10 |
| Scorecard overall | 7.4/10 |
| Agent satisfied | `no` |

Blocked on the open question below.

## Goal

Add one line to `README.md` saying Langfuse settings come from the shared Vault path. No code change.

## Source plan (pointer)

| Field | Value |
|-------|--------|
| Origin | `none` (task text only) |
| Pointer | session task |
| Summary | One README line; plan only; no code |
| Catalog | `am-dev-agent` (own repo and domain), port 8095, `/mcp` |
| Context files | `README.md`, `.am.yaml`, `docs/AI.md`, `helm/vault-mappings.yaml`, `helm/values*.yaml`, `.env.example` |
| Analysis source | `am-dev-agent`: local. `am-asrax-ai`: not read (no local clone, `gh` not installed) |
| Coverage | `partial`: the README is the right place, the claim is not supported by this repo |
| AM gaps | which service reads Langfuse settings, and from which Vault path |

## Current system (verified)

- The only tracked mention of Langfuse is a context-seed string in `src/am_dev_agent/adapters/research_cache/seeder.py`: "Langfuse traces: Jarvis LangfusePort (session start/cache hit emitted as session logs...)".
- `helm/vault-mappings.yaml` and `helm/values.yaml` map no `LANGFUSE_*` key. `.env.example` has none.
- Vault paths named in `helm/values.<env>.yaml`: `services/am-dev-agent`, `infra/postgres`, `infra/redis` (the last two in dev and preprod). None is for Langfuse.
- `README.md` already says secrets come via Vault paths.
- Vault itself was not checked (MCP server needs authorization).

## Open questions

1. Which line should go in the README?
   - **B (recommended):** "Langfuse: am-dev-agent reads no Langfuse settings; see Jarvis (`am-asrax-ai`) for tracing." The first half is verified here; the Jarvis half rests on the seeder string.
   - **A (as asked):** "Langfuse settings come from the shared Vault path `<path>` (read by `<service>`)." Needs the path and service from the owner.

## Change (after the answer)

- `README.md`: one bullet directly under the "secrets via **Vault** paths" bullet in the intro list. No other file.
- Check: `git diff --stat` shows `README.md` only, one insertion.

## World-class feature map

- P0: one accurate README line.
- P1: if this service should emit Langfuse traces itself, plan that separately (code and Vault mappings).
- P2: none.

## Sections that do not apply

- First-run, latency, identity, state/money, isolation: N/A (no runtime change).
- UI previews: `n/a — not requested`.
- Unit tests, Postman, deploy: N/A (documentation only).
- `architecture.drawio`: not created; no component or flow changes.

## Failure modes and corner cases

| Case | Trigger | Expected | Covered by |
|------|---------|----------|------------|
| Note names a path this service does not read | Wording A without confirmation | Do not merge it | owner answer |
| Secret value copied into README | Editing from a Vault read | Path name only | diff review |

## Out of scope

- Code, Helm, Vault mappings, Vault contents.

## Agent scorecard

| Dimension | Score /10 | Evidence or gap |
|-----------|-----------|-----------------|
| Product / features | 6 | Wording undecided |
| Architecture / design | 6 | Owning service unconfirmed; no diagram |
| Data / identity / contracts | 5 | Vault path unknown |
| State / money / consistency | 9 | N/A |
| Reliability / failure | 9 | N/A |
| Security / authz | 8 | No secret values involved |
| Observability | 6 | Tracing ownership unconfirmed |
| Testability | 8 | Diff check only |
| Operability / rollout | 9 | No rollout |
| TODO / implementability | 8 | Ready once wording is chosen |
| **Overall (mean)** | 7.4 | |

## Adversarial review

| Severity | Finding |
|----------|---------|
| Major | The requested sentence could send readers to Vault settings that this service never reads |

- Blocker/Major count: 1. Agent satisfied = no.
