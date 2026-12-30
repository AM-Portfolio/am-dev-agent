# CLI LLM gateway: let Asrax services call coding CLIs like an LLM API

Status: sections 1-13 approved (`design approved`, 2026-12-30) and built and deployed in dev. Section 14 is a NEW proposal: docs only until the owner sends `design approved` again.
kind: feature | lead repo: am-dev-agent | other repos touched: am-mkt-agents (config only) | env: dev first
Agent satisfied: **no** (open questions below; no architecture.drawio yet)

## 1. Goal (plain words)

Today the mkt agent asks LiteLLM for a model answer. The `gpt-4o-mini` route is billed through
Together AI and answers HTTP 402 (out of credit). You asked: can the coding CLIs we already run
(Claude Code, Codex, Cursor, Antigravity) be turned into one small API, so Asrax services send a
prompt and get an answer, with no separate API key?

This plan answers two things: (1) how it would be built, (2) whether it is cheaper than calling
model APIs directly. The cost answer decides whether (1) is worth building.

### Decision from the owner (2026-12-30)

"I have many subscriptions running, so I want to use them for now, and fall back to LiteLLM once the
budget and tokens are over, to save money."

So the order for every Asrax LLM call becomes:
1. **Subscription CLIs** (through the gateway, section 6), cheapest first.
2. When a subscription is capped, slow or logged out: **LiteLLM paid route** (API key, per token).

Risks the owner accepts or must confirm (not hidden):
- **Terms.** Anthropic's official page says Pro/Max logins must not power products or automated services.
  Using it can get the account limited. Plan keeps Claude's subscription backend **off by default** behind
  one switch, so it can be turned on or off without code. Codex, Cursor and Antigravity terms still unconfirmed.
- **Shared quota.** The same subscription also serves the owner's own coding sessions. Gateway traffic eats
  that quota, so it gets its own daily cap (section 6) to leave room for people.

## 2. Source and what exists today (verified)

| Fact | Where |
|---|---|
| am-dev-agent owns CLI backends: Claude Code, Codex, Antigravity, OpenHands, Hermes (spawn needs `claude` / `codex` on PATH) | `am-dev-agent/README.md` |
| It runs coding **sessions** (start, poll events), in git worktrees. No "prompt in, text out" call | `am-dev-agent/README.md`, tools list |
| Dev cluster has `am-dev-agent-dev` and four CLI worker deployments (claude, codex, cursor, antigravity), all **0/0** | hub `k8s_resources_list`, ns `am-apps-dev` |
| Worker image `…/am-dev-agent-cli:local-amctl-rules`. CLI logins are done **by hand** inside the pod | `deploy/preprod-cli-worker.yaml` header |
| `am-dev-agent-dev` scaled to 1 on 2026-12-30: pod stuck `ErrImagePull` (image `local-pool-12251800` not in ghcr) and Vault mount 403 for `temporal_TEMPORAL_HOST` | hub events, ns `am-apps-dev` |
| mkt agent calls `{LITELLM_BASE_URL}/chat/completions` (OpenAI shape) with `LITELLM_MASTER_KEY`; model from `MKT_LLM_MODEL` | `am-mkt-agents/mkt-agent/llm/client.py` |
| LiteLLM at `litellm.asrax.in` lists routes: together-llama-turbo, claude-sonnet-5-5, gpt-4o-mini, mkt-planner, fin-llm | hub `litellm_list_models` |

Coverage of the idea by the repo: **partial**. CLI spawn, workers and images exist. A "one-shot prompt to
text" path, an OpenAI-shaped endpoint, auth for it and a login that survives restarts do not.

## 3. Can a CLI be an API? Facts per CLI (from vendor pages, 2026-12-30)

| CLI | Headless (no screen) mode | Subscription login allowed in a service? | API-key mode | Notes |
|---|---|---|---|---|
| Claude Code | `claude -p` (print), JSON output | **No.** Anthropic says developers building products must use API keys; do not route requests through Free/Pro/Max login for users. Consumer terms bar scripted access except via API key or where permitted. A Feb 2026 report says rules were "clarified" and some third-party use is fine; the official legal page wins. | Yes (Console API key) | Using it with an API key = same price as calling the API, plus CLI overhead |
| Codex CLI | `codex exec` | Plan limits exist (5-hour window plus weekly). OpenAI pricing pages describe the API-key option as the one meant for automation / CI. I did not find a statement that service use of a plan login is allowed | Yes, billed at API price | Headless detail not confirmed on the pages I could read |
| Cursor CLI (`agent`) | `-p` / `--print`; `CURSOR_API_KEY` env for scripts | Official headless mode exists; pricing "same as IDE for your plan". Team admins can disable print mode | Cursor API key | Cursor is a coding agent, not a plain model API |
| Antigravity CLI (`agy`) | Official "headless mode" page. One unofficial report says `agy -p` is broken | Not found | Gemini API key in CI is the documented path | Verify by test before trusting |

Not verified: exact current plan prices for Claude, ChatGPT and Antigravity; exact Codex headless flags.
Cursor plan prices ($20 / $60 / $200 a month) come from a third-party guide, not Cursor.

## 4. Cost: direct API key vs turning a CLI into an API

Rough size of one mkt `finalize` call: about 5k–10k tokens in, 2k–4k out (estimate, not measured;
measure with Langfuse before deciding).

| Route | What you pay | Cost per finalize call (estimate) | Limits | Fit |
|---|---|---|---|---|
| **A. LiteLLM → cheap model (gpt-4o-mini or similar)** | per token, pennies | well under 1 US cent | provider rate limits | Best for plain text and JSON |
| **B. LiteLLM → OpenRouter** | per token + small fee, many models, some `:free` | cents or less | free models are rate-limited | Good fallback, one key |
| **C. Claude Sonnet via API key** | per token. Sonnet 5.x about $2–3 per million input and $10–15 per million output (pages disagree; newer one says $2/$10 intro). Cache reads about 10% of input price, batch 50% off | roughly 1–5 cents | high | Best quality. Use caching |
| **D. CLI on a subscription, wrapped as API** | flat monthly plan | looks like 0 per call | 5-hour and weekly caps, parallel runs hit them | **Blocked for Claude by terms.** Unconfirmed for the others |
| **E. CLI with API key, wrapped as API** | same per-token price as C | same as C **plus** extra tokens the CLI adds (system prompt, tools) | same as C | Pointless: costs more than C |

Conclusion:
- At the mkt agent's volume (tens of calls a day) **direct API is the cheapest in total**: pennies a day,
  fast, clean JSON, no login to babysit.
- The flat-fee saving of a subscription only appears at high, steady volume, and that is exactly where
  caps and the terms problem bite.
- A CLI gateway only makes sense when the caller needs **CLI abilities** (read or edit files, run tools),
  not plain text. That is a different feature from "replace LiteLLM".

## 5. Recommendation

Updated after the owner's decision: **build the gateway, subscription first, LiteLLM as fallback.**

1. **Still needed now (no new code):** the fallback route must have credit, otherwise the safety net is
   empty. Point `MKT_LLM_MODEL` / the fallback at a LiteLLM route with credit (`mkt-planner` first), top up
   Together AI, or add OpenRouter. This also unblocks the dev flow test today.
2. **Build the gateway** (section 6) with the fallback chain below. Start with **one backend** (suggest
   Cursor or Antigravity, whose headless modes are official), prove it in dev, then add the others.
3. **Claude subscription backend:** built but disabled by default (terms risk, section 1). Owner switches it on.

## 6. Design (only if approved)

One new feature slice in am-dev-agent: `features/llm_gateway/`.

- **Endpoint:** `POST /v1/chat/completions` (OpenAI shape: `model`, `messages`, `response_format`),
  `GET /v1/models`. Model names map to backends: `cli-claude`, `cli-codex`, `cli-cursor`, `cli-agy`.
- **Auth:** a gateway key from Vault (new key, own path), checked on every call. Cluster-internal service
  only, no public ingress.
- **Adapter per backend** (small, one file each, reuse `adapters/coding/registry.py`):
  builds the command (`claude -p --output-format json`, `codex exec`, `agent -p`, `agy` headless),
  sends the prompt on stdin, reads the answer, returns it in OpenAI shape with token counts if the CLI gives them.
- **JSON help:** strip prose around a JSON reply; if it still does not parse, one retry with "JSON only",
  then a clear error. Callers (the mkt agent) already fail closed on bad JSON.
- **Limits:** max parallel runs per backend (default 1–2), queue with timeout, per-call time limit,
  429 with `Retry-After` when full. A failing CLI marks the backend unhealthy so LiteLLM can fall back.
- **Fallback chain (two levels):**
  - Level 1, inside the gateway: model `cli-auto` tries enabled backends in a configured order
    (cheapest or least-used first). A backend that returns "cap reached", times out or is logged out is
    skipped for a cool-down (until its reset window or N minutes) and the next backend is tried.
  - Level 2, in LiteLLM: a model group for the gateway with `fallbacks` to the paid route
    (`mkt-planner` / `gpt-4o-mini` / OpenRouter). When the gateway answers 429, 503 or 504, LiteLLM
    sends the same request to the paid route. The mkt agent sees one model name and never knows.
  - LiteLLM already supports retries, fallbacks and cool-downs in its router config; **no custom fallback
    code** in the mkt agent. Needs the LiteLLM config owner (open question 5).
- **Budget guard:** each backend has a configurable daily call cap and a "reserve for people" share, so
  gateway traffic cannot drain a subscription the team also uses by hand. Over the cap = 429, fallback
  starts. Counters kept in memory plus a small file on the volume (no database, as in am-dev-agent today).
  The real CLI cap message (5-hour or weekly) also triggers the cool-down.
- **Spend visibility:** gateway reports calls, tokens (when the CLI gives them), cap hits and fallbacks per
  backend on `/metrics`, so the saving is measurable (calls served by subscription vs by the paid route).
- **Login:** persistent volume for the CLI home (as in `preprod-cli-worker.yaml`). Login by hand, once.
  `/healthz` per backend says "signed in" or "login needed".
- **Hook into Asrax:** add the gateway to LiteLLM as an OpenAI-compatible route (preferred, so fallbacks
  and spend logs stay in one place), or set `LITELLM_BASE_URL` for one service. **No mkt code change.**
- **Not in scope:** file edits or tool use through the API, streaming, replacing LiteLLM, any change to
  coding sessions, reels, Studio.

## 7. First-run

Fresh pod: no CLI is signed in, so `/healthz` reports `login needed` and every call returns 503 with that
reason. Person runs the one-time login in the pod. After a restart the volume keeps it.
No broker or money concept applies.

## 8. Latency and consistency

Each call starts a process: expect 10–60 s, large prompts longer. Callers need a time limit of at least
120 s (mkt finalize already waits on long LLM calls; to be confirmed). Not suitable for anything a user waits on.
No hard p99 promised.

## 9. Corner cases

| Case | Trigger | Expected | Covered by |
|---|---|---|---|
| CLI not signed in | fresh or expired login | 503 `login needed`, backend unhealthy | unit (adapter) + dev check |
| Wrapped JSON | CLI returns text around JSON | JSON extracted; else one retry, then error | unit |
| Parallel calls | 5 calls at once, limit 2 | 2 run, rest queue or get 429 | unit |
| Timeout | CLI hangs | process killed, 504, no zombie | unit |
| Plan cap hit | 5-hour or weekly limit | 429 with reason, LiteLLM falls back | unit with fake CLI |
| Bad key | missing or wrong gateway key | 401, nothing runs | unit |
| Huge prompt | over CLI limit | 413 with size | unit |
| Subscription not permitted | terms say no | backend disabled in config, API-key mode only | config test |
| Pod restart | rollout | login kept (volume), health recovers | dev check |
| All CLIs capped | every backend in cool-down | gateway 429, LiteLLM serves from the paid route, answer still arrives | unit + dev check |
| Fallback route has no credit | paid route also 402 | caller gets a clear error naming both failures, no silent loop | dev check |
| Quota drained by gateway | many calls in a day | daily cap stops gateway calls, people keep their share | unit |
| Backend recovers | cap window ends | cool-down expires, backend used again | unit (fake clock) |
| Answer differs by backend | different CLI/model per call | JSON shape check is the same for all; schema failure counts as backend failure, tries next | unit |

## 10. Test plan

1. Unit tests with a fake CLI script (no real login): happy path, wrapped JSON, timeout, cap, auth, queue.
2. Dev: one real call per signed-in backend; compare answer shape with a direct LiteLLM call.
3. Dev: mkt `finalize` through the gateway route, 5 calls, check JSON parse rate and time.
4. Not verified until run: real login survival across restart, terms confirmation, Antigravity `-p`.

## 11. Open questions (need your answer)

Answered: subscriptions first, LiteLLM fallback (section 1). Owner has Cursor, Antigravity and Claude
subscriptions. Shape: **one shared service (not a library)**, added to LiteLLM as a route, so every repo
that already uses LiteLLM can use it by changing a model name. OpenRouter is not part of this feature;
it is only an optional paid fallback behind LiteLLM. Still open:

1. Backends in order: Cursor first, then Antigravity (official headless modes), Claude last. Agent
   suggestion, owner to confirm. Each one's terms for automated use still need checking.
2. Claude subscription backend: keep it built but **off by default** (suggested), or leave it out?
3. Daily cap per backend and the share kept for people (suggest start low, e.g. 50 calls a day, and tune
   from the metrics).
4. Where may it live: inside `am-dev-agent` (suggested) or its own small service?
5. Who edits the LiteLLM config (fallback group and the paid route)? Without this, level 2 cannot work.
6. Which paid route is the fallback: `mkt-planner`, `gpt-4o-mini`, or OpenRouter? It must have credit.

## 12. Rollout

dev only. Image built locally and pushed (ghcr login via `am deploy` is broken; use docker push +
`--skip-build`). Prod and preprod need a separate approval. Fix first: dev-agent image missing in ghcr and
the Vault 403 on its secret.

### Build status (2026-12-30)

Code is in `src/am_dev_agent/features/llm_gateway/` (settings, commands, runner, jsonfix, state, service, api)
with `tests/features/test_llm_gateway.py` (24 passed; cool-down and Claude-off checks proven to fail when
broken). Endpoints are under `/v1/llm` (`/chat/completions`, `/models`, `/health`, `/metrics`), not
`/v1/chat/completions`, so they cannot clash with the existing API; LiteLLM `api_base` = `http://<svc>:8095/v1/llm`.

**Deployment finding:** the main `am-dev-agent` image is `python:3.12-slim` with **no CLIs**. The gateway must
run where `cursor-agent`, `agy` (and optionally `claude`) are installed and signed in: the CLI worker pod
(`am-dev-agent-cli:*`, persistent home volume). Not deployed. Needs from the owner: where the CLI worker image
is built, the gateway key in Vault, and the by-hand logins.

## 13. Scores (agent view)

Delivery 8, Design 8. Agent satisfied: **no**. Missing: the `am-architecture` pack update (section 14.11, replaces the draw.io), answers to section 11,
measured token volume, vendor terms confirmed in writing, a LiteLLM config owner for the fallback.

Sources: Anthropic legal and compliance page (code.claude.com/docs/en/legal-and-compliance), Claude pricing
page, OpenAI Codex pricing and usage-limit pages, Cursor headless docs, Antigravity headless docs.

## 14. Update 2026-12-30: layout, how a repo reaches a worker, and keeping the logins (PROPOSED)

Source: `docs/ADR-002-shared-state-and-workers.md`, `src/am_dev_agent/worker/workspace.py`,
`adapters/repo_source/mirror.py`, `deploy/cli-setup.Dockerfile`, `docs/worker-clis/LOGINS.md`
(worker-names working copy). Code was read, not run. ADR-002 status is still "proposed".

### 14.1 What stays separate

| Piece | Where | Job |
|---|---|---|
| Dev agent API (control plane) | `am-dev-agent` | queue, repo leases, approvals; never touches code |
| Workers, one per CLI (cursor, antigravity, claude, codex) | `am-dev-agent`, one image, CLI chosen by env | pull the repo, run the CLI, push the branch |
| LLM gateway | `am-dev-agent`, own deployment (`deploy/gateway/`) | plain prompt-to-answer API, public with a key |
| amctl | its own repo (used by every service) | fills the CLI home with skills, rules, agents, MCP |
| CLI home volume | one per environment | logins + the skills/MCP that amctl wrote |

Gateway and workers share code, so they stay in one repo (needs the `feature/session-resume` and
`feature/worker-cli-names` branches joined first). amctl is not merged in: the login pod image copies it at build time.

### 14.2 How a repo reaches a worker (ADR-002)

1. Request reaches the API, which queues it. 2. A repo **lease** (Redis lock with expiry) stops two sessions
editing one repo. 3. The API starts one worker Job per session with the chosen CLI. 4. The worker clones from the
VPS **mirror** (`git clone --reference`, only the difference comes from GitHub; token only through the askpass
helper) and makes a worktree on the session branch (resumes it if pushed, else starts from `main`/`master`).
5. The CLI runs there with skills and MCP from the mounted CLI home. 6. WIP commits are pushed to the session
branch (never forced). 7. The Job ends and its disk is discarded; the pushed branch is the only durable copy.
Merging needs approval. The gateway is not part of this path.

### 14.3 Skills and MCP

One login pod (worker image + amctl) runs `am ai sync` into the shared CLI home. Every worker mounts that home.
Updating a skill or MCP setting = rebuild and rerun the login pod once, not once per worker.
The gateway mounts the same home today, so it also sees skills and MCP files. It does not need them.

### 14.4 Logins and moving workers

Today: logins are done by hand (device login, `LOGINS.md`) and live only on the CLI home volume. Nothing is in Vault.
`LOGINS.md` says one shared volume; `deploy/dev-cli-worker.yaml` also defines one volume per CLI. Which is live is not yet checked.

| Case | Result |
|---|---|
| Move workers inside one cluster | mount the same volume, logins stay |
| Move to another cluster (preprod, prod) | volume does not travel: copy the login files or sign in again |
| Volume deleted or cluster rebuilt | logins lost unless backed up |

**Vault as a restore point (proposed):** store each CLI's login files under its own Vault path
(for example `apps/{env}/infra/cli-logins/<cli>`), and add a start-up step that copies them into an
**empty** home only. The volume stays the live copy because the CLIs renew their tokens and rewrite the files; a
stale Vault copy can stop working. So a periodic copy back from the volume to Vault is part of the design, and
one sign-in may still be needed after a long gap.

Rules for it:
- Agent tools here cannot write Vault and must not open login files. The owner (or a script the owner runs)
  does the copy; file contents never go to chat or logs.
- Per-CLI paths and tight Vault policy; the gateway role may read only cursor and antigravity.
- Claude's subscription login stays off by default (section 1 terms risk); storing it does not change that.

### 14.5 Steps (after approval)

1. Check which login volumes are live in dev and list the file names each CLI keeps (names only).
2. Back up each login folder before any move.
3. Join the two branches; one worker image, CLI chosen by env.
4. Gateway mounts only cursor and antigravity logins, without the skills/MCP files.
5. Restore-from-Vault step and the periodic copy-back; owner runs the first copy.
6. One status check: login state and quota per CLI.

### 14.6 Not verified / open
- Whether the worker Jobs run in dev now; whether several Jobs can mount the CLI home at once (volumes are ReadWriteOnce).
- Whether each CLI keeps its token in a file (restorable) or in a system keychain (not restorable).
- Who runs the Vault copy and how often.

### 14.7 One repo, one folder per piece, and GitHub deploy (PROPOSED)

Asked by the owner 2026-12-30: keep everything in `am-dev-agent` with a clear folder per piece, and deploy
the code, the gateway and the worker setup from GitHub Actions.

**What exists (verified by reading, nothing run)**
- `.github/workflows/am-dev-agent.yml`: tests, then publishes the API image through
  `am-pipelines/.../central-build-publish-contabo.yml`. Triggers on `src/**`, `pyproject.toml`, `Dockerfile`, `helm/**`.
- `.github/workflows/direct-deploy.yml`: the one manual deploy (`service`, `environment`, `image_tag`). Its service list
  has only `am-dev-agent`, and `working_directory` is fixed to `.`.
- Root `.am.yaml` + `Dockerfile` + `helm/` = the API. `deploy/gateway/` = the gateway (`.am.yaml` + `helm/`).
  The repo's default branch is `master` (checked with git), but the root `.am.yaml` says `ref: main` and
  `am-dev-agent.yml` lists `main` and `develop` but not `master`. One branch name for deploy and CI has to be decided in
  Stage 0 (14.9). The earlier note "change the gateway's `ref: master` to `main`" was wrong.
- `central-build-publish-contabo.yml` takes `working_directory`, `image_name`, `build_context`, `dockerfile`;
  `central-deploy.yml` takes `service_name`, `working_directory`. So extra services in this repo can reuse them.
- Session workers are **Jobs the API creates** (`adapters/dispatch/job_manifest.py`: worker service account, CLI-home
  volume, mirror volume). The Deployments in `deploy/dev-cli-worker.yaml` are login pods, not the workers themselves.

**Layout (recommended; the API stays where it is so CI paths do not break)**

```
am-dev-agent/
  .am.yaml  Dockerfile  helm/          API (unchanged)
  src/am_dev_agent/                    ONE shared Python package: features/, adapters/, worker/, shared/
  deploy/
    gateway/    .am.yaml  Dockerfile  helm/         LLM gateway
    worker/     .am.yaml  Dockerfile  helm/         worker image the API's Jobs use (CLI chosen by env)
    cli-login/  cli-setup.Dockerfile                login-pod image (amctl copied in at build time)
  (RBAC, volumes, mirror refresher and the login pods live in am-infra-automation, see below)
  docs/<piece>/                        one doc folder per piece (cli-llm-gateway, worker-clis, ...)
```
Not recommended: one Python package per piece, or moving the API into a subfolder. They share code, and moving
the API changes every CI path for no gain.

**GitHub workflows (extend the two that exist; no new per-service files)**
1. `am-dev-agent.yml`: keep the test job; add a publish job for the worker image, then one for the gateway image
   (it builds on the worker image, so `needs`). Add `deploy/**` to the path filters.
2. `direct-deploy.yml`: **not extended** (owner decision 2026-12-31, section 14.13). Dev deploys are always amctl with Helm from the laptop
   (`am deploy --env dev --via helm`). CI only builds and pushes images; it never deploys the gateway or the worker.
3. Per the repo rules: do not merge to `main` until the CI run has finished.

**Decisions (owner, 2026-12-30) and what CI cannot do**

1. **Cluster pieces live in `am-infra-automation`** (not `am-infra`, which is no longer used; not Helm; not `am-gitops`).
   **Superseded in part by 14.10: the `dev/apps` stack can replace the whole cluster, so adoption of the existing live objects is deferred.**
   It already creates namespaces, service accounts and Kubernetes manifests for dev in `terraform/kind-fleet/dev/apps`
   (`kubernetes_namespace`, `kubernetes_service_account`, `kubernetes_manifest`, Vault CSI auth), so these fit there:
   - worker service account, Role and RoleBinding for creating Jobs (from `worker-rbac.yaml`, `dev-worker-rbac.yaml`)
   - the volumes: CLI home and repo mirror
   - the repo-mirror refresher (from `mirror.yaml`, `dev-mirror.yaml`)
   - the login pods, created with 0 replicas; scale to 1 only to sign in (amctl allows `scale` on dev and preprod)
   This also removes the raw `kubectl apply` that amctl refuses on purpose. An `am-infra-automation` change is applied
   by the owner or its own pipeline; agent tools here cannot apply Terraform. Images stay built from `am-dev-agent`,
   and the image tag is a Terraform variable. Until it is applied, the old YAML stays in `am-dev-agent/deploy/` as the
   reference, and it stays there afterwards. Removing it is a separate decision by the owner.
2. **CI may read `amctl`, for the login-pod image only (recommended).** Other workflows in `am-pipelines` already
   check out other AM repos with `secrets.AM_GITHUB_PAT || secrets.GITHUB_TOKEN`, so this follows an existing pattern.
   The login-pod image is a sign-in tool, not a service, and the catalog changes rarely, so:
   - a separate job builds it, only on manual run or when `deploy/cli-login/**` changes, not on every push;
   - it checks out `AM-Portfolio/amctl` at a pinned input `amctl_ref` (default `main`) and builds with that as context;
   - if the token cannot read `amctl`, fall back to building on the laptop as today (nothing breaks).
   Rejected: publishing amctl as its own image first. It is cleaner but needs a new pipeline in another repo
   for a rarely rebuilt image.
   Not verified: that `AM_GITHUB_PAT` exists for this repo and can read `amctl`.

**What CI cannot do, and what is still open**
- First sign-in of each CLI is by hand (or the Vault restore point in 14.4). CI cannot log a CLI in.
- Terraform changes in `am-infra-automation` need a plan review before apply. I have not read that stack line by line,
  and an earlier plan there showed unrelated pending edge changes, so apply with `-target` only.
- Not verified: how the central workflows handle a non-root `working_directory` plus a Dockerfile outside it
  (the gateway case). A dev run of the workflow would show it.

**Steps (after approval)**
0. Stage 0 first (14.9): commit everything, merge into `develop`, push; development starts from `develop`.
1. The two branches are joined by Stage 0. 2. Create `deploy/worker/` and `deploy/cli-login/` with a
`.am.yaml` and `helm/` where a service is deployed. 3. In `am-infra-automation` (own branch): add RBAC, volumes, mirror
refresher and the 0-replica login pods to the dev `apps` stack; owner reviews the plan and applies with `-target`.
4. Phase A: deploy and test everything with amctl in dev (14.8). 5. Only when Phase A is green, Phase B: extend the
two workflows, add the on-demand login-pod job with the `amctl` checkout, and run them (14.8). 6. Keep the old YAML
in `am-dev-agent/deploy/` (nothing is deleted without the owner's explicit yes). 7. Record the result in DEPLOY.md.

### 14.8 Test plan: Phase A with amctl, then Phase B with the GitHub workflows (PROPOSED)

Order set by the owner 2026-12-30: first deploy with amctl in dev and confirm everything works; only then set up the
GitHub pipelines with the `am-pipelines` workflows. Phase B does not start until every Phase A row passes.
Targeted tests only (no full suite each round). Nothing is "done" until the row has been run; unrun rows stay "not verified".

**Phase A: amctl, dev only (laptop Helm is a local check, not a merge gate)**

| # | Check | How | Pass when |
|---|---|---|---|
| A1 | Pre-deploy checks | `am deploy doctor --env dev`; `am deploy --env dev --dry-run` from `deploy/gateway/` and `deploy/worker/`; confirm `helm/` has values files only | no errors; Vault path and image pull secret named correctly |
| A2 | Unit tests of what changed | gateway tests (`tests/features/test_llm_gateway.py`), the worker tests touched by the move, amctl `test_vault_kubeconfig.py` | all pass; none skipped silently |
| A3 | Infra stack (owner applies with `-target`) | volumes bound, worker service account and Role exist, mirror refresher present, login pods at 0 replicas | `kubectl get` through amctl shows each; nothing else in the plan changed |
| A4 | Worker image deploys | `am deploy --env dev --via helm` (build local, `docker push`, `--skip-build`) | pod or Job pulls the image, no `ImagePullBackOff` |
| A5 | Gateway from its new folder | same command from `deploy/gateway/`; `/healthz`; `/v1/llm/health` with key; one chat on `am-dev` and `llm-dev` | 200 and an answer; no key or wrong key gives 401 |
| A6 | Gateway is lean | list what the gateway pod can see in the CLI home | only cursor and antigravity logins; no skills or MCP files; no Claude login |
| A7 | Login pod and amctl feed | build login-pod image with amctl; scale login pod to 1; run `am ai sync`; run `docs/worker-clis/check-mcp-skills.sh` | skills, rules and dev MCP present for each CLI; scale back to 0 |
| A8 | Logins kept | restart a login pod and a worker Job; `agy login --status` and the other CLI status checks | still signed in, no new login |
| A9 | Worker end to end, per CLI (cursor, antigravity, claude, codex) | start one small session on a scratch branch of a test repo through the dev agent | Job starts; repo comes from the mirror; WIP pushed to the session branch; Job ends; lease released |
| A10 | Resume and lease | kill the Job mid-run; start the same session again; start a second session on the same repo | resumes on the pushed branch; second session waits or is refused, no two writers |
| A11 | Vault restore point (only after the owner approves it) | owner copies one CLI's login to Vault; mount an **empty scratch volume**; run the restore step | CLI reports signed in; real volume untouched. If the CLI keeps its token in a keychain: record "not restorable" |
| A12 | Dev agent uses both | dev agent calls the gateway for a plain question, and a worker for a coding task | both answer; gateway traffic does not appear as a session |

**Phase B: GitHub workflows, build and push only** (feature branch first; per repo rules do not merge to `main` until the run has finished). No GitHub deploy: dev is always amctl + Helm (owner decision 2026-12-31, section 14.13)

| # | Check | How | Pass when |
|---|---|---|---|
| B1 | CI builds all three images | extended `am-dev-agent.yml` on the feature branch | tests pass; API, worker and gateway images in ghcr with the run's tag |
| B2 | Gateway deploys from the CI-built image | `am deploy --env dev --via helm --skip-build --tag ci-<sha7>` from `deploy/gateway/` (amctl, laptop) | Helm applies `values.yaml`, `vault-mappings.yaml` and `values.dev.yaml`; pod Ready; A5 repeated and passes |
| B3 | Worker image from CI | owner sets Vault `DEV_AGENT_WORKER_IMAGE` to the CI tag, restarts the API (rollback: old value) | A4 and one A9 run pass |
| B4 | Login-pod image job | on-demand job with `amctl` checked out at `amctl_ref` | image built; if the token cannot read `amctl`, job fails clearly and the laptop build stays the fallback |
| B5 | Guard rails | scan the CI log for secrets; confirm `direct-deploy.yml` is unchanged and offers only the API | no secret printed; no gateway or worker deploy exists in GitHub |
| B6 | After merge to `main` | owner merges once B1 to B5 are green; run again from `main` | same CI results from `main` |

**Not verified until run:** pushing to the existing ghcr packages with the workflow token (B1; needs the repo added to each package's Actions access);
whether `AM_GITHUB_PAT` can read `amctl` (B4); the keychain question (A11); whether several Jobs can mount the CLI
home at once (A9, A10). A `REPORT.md` is written only after the rows above have been run and pass.

### 14.9 Stage 0: commit everything and bring it together on `develop` (PROPOSED)

Asked by the owner 2026-12-30: before any new development, commit all current changes, merge the latest worktrees
into `develop` (create `develop` from the default branch if it does not exist), push, then start the new work from there.

**Rules for the whole plan (owner, 2026-12-30)**
- **No existing feature or file is deleted or broken.** New files are added beside the old ones. The old ones stay until the
  replacement is running and checked, and are removed only on the owner's explicit yes. Volumes that hold data (CLI logins,
  repo mirror) are never recreated or deleted by any step.
- Commit only by file path, never `git add -A`: several worktrees hold other people's unfinished work.
- Scan each diff for secrets before every commit (`.env` and `logs/` are git-ignored here; kubeconfigs, tokens and CLI login
  files must never be added). No force-push. Push only after the owner says yes.

**Facts (read from git, 2026-12-30)**
- The default branch is **`master`** (`8dcbba3`, PR #12). There is no `main` and **no `develop`** on GitHub.
- Most branches hold no commits of their own. They sit on `master` and carry only **uncommitted** work:

| Worktree | Branch | Uncommitted files | Own commits beyond master |
|---|---|---|---|
| `am-dev-agent` | `feature/session-resume` | 26 (gateway + docs + other work) | 1 (`e7fd234`), but 93 commits behind master |
| `am-dev-agent-wt-worker-names` | `feature/worker-cli-names` | 18 | 0 |
| `am-dev-agent-wt-daily-metrics` | `feature/daily-metrics` | 71 | 0 |
| `am-dev-agent-wt-agent-usage` | `feature/agent-usage` | 7 | 0 |
| `am-dev-agent-wt-mirror-missing` | `fix/mirror-missing-repo` | 6 | 0 |
| `am-dev-agent-wt-merge-persist` | `fix/merge-queue-persist` | 2 | 0 |
| `am-dev-agent-wt-skill-profiles` | `feature/skill-profiles-router` | 0 | 1 (`56a60e9`), 93 behind master |
| quality, shared-state, skill-profiles-deploy, github-workflows | | 0 | 0 (already inside master) |

- The gateway sits on a branch that is 93 commits behind `master`. The worker setup is on `master` itself. So the gateway must be
  merged onto the current base, and conflicts are possible (it edits `app.py` to register its router).

**Steps**
1. **Snapshot first.** For each worktree with uncommitted files, save `git diff`, `git status` and the list of new files to a folder
   outside the repos (for example under the user's home). Nothing is lost if a merge goes wrong.
2. **Commit in each worktree, on its own branch**, by path, with a conventional message. The `am-dev-agent` worktree needs two or
   three commits: the gateway (code, deploy files, tests, docs) on its own, the other 26-file work separately. The owner confirms what
   the 71 files in `daily-metrics` and the others are before they are committed (not mine).
3. **Create `develop` from `origin/master`** (no `develop` exists). Do not use `main`.
4. **Merge into `develop`, one branch at a time, newest base first**, running only the targeted tests after each merge, and stopping to
   show any conflict instead of resolving it silently. Proposed order:
   1. `feature/worker-cli-names` (worker setup, deploy files, login docs)
   2. `feature/daily-metrics`, `feature/agent-usage`, `fix/mirror-missing-repo`, `fix/merge-queue-persist`
   3. `feature/session-resume` (gateway; merged onto the new base)
   4. `feature/skill-profiles-router` only if the owner still wants it: it is one old commit and `skill-profiles-on-shared-state`
      already reached `master`.
5. **Check what a push to `develop` triggers before pushing.** `am-dev-agent.yml` already lists `develop` and `feature/**` and runs
   tests then `central-build-publish-contabo.yml`; what that does on a non-default branch (publish only, or a preprod sync) is **not
   verified**. Read it first. Then push `develop` only, no force. Feature branches are pushed only if the owner asks.
6. **Start the new work from `develop`:** one branch and one worktree for it (suggested `feature/dev-agent-monorepo`, folder
   `wt-dev-agent-monorepo`), then the steps in 14.7 and the tests in 14.8.
7. **Other repos with uncommitted work from this thread** (`amctl`: vault_kubeconfig recovery rules + tests; `am-infra-automation`:
   one line `"llm"` in `dev/edge/main.tf` next to the owner's own unfinished edits; `asrax-studio` and `am-mkt-agents`: post-request
   work). Each is committed on its own feature branch by path only. The `main.tf` line cannot be committed without the owner's other
   edits in the same file, so the owner decides. Nothing is pushed.

**Open questions for the owner**
1. Deploy and CI branch name: the repo uses `master`; `.am.yaml` and the workflows say `main`. Use `master`, or add `master` to the
   workflow triggers? (Suggested: keep `master`, fix `.am.yaml` and the workflow lists.)
2. Is `feature/skill-profiles-router` (commit `56a60e9`) still wanted?
3. Confirm the 71 uncommitted files in `daily-metrics` and the others should be committed as they are.

### 14.10 Independent review of this plan: findings and corrections (2026-12-30)

An independent read-only reviewer read both worktrees, the two `am-pipelines` workflows, the `am-infra-automation` dev stack,
amctl, and read the live dev cluster through the hub (no secrets). I confirmed two of its findings myself in the files (marked
**confirmed**); the rest are its reading and are **not verified** by me. Verdict: the folder idea is fine; the cluster-ownership move and
the CI reuse were not safe as first written. Corrections below replace the earlier text where they differ.

**C1. Do not touch existing live cluster objects through Terraform now (replaces 14.7 decision 1).**
- **Confirmed:** `am-infra-automation/terraform/kind-fleet/dev/apps/main.tf:32-34` says applying `node_shape = "split"` to an existing
  one-node Kind **replaces the cluster**. The reviewer found the live dev cluster has one node. `-target` does not isolate this, because
  the namespace resources depend on the cluster module. A mistake there loses every volume, including the CLI logins and the mirror.
  State is a local file on the owner's laptop, with no lock and no copy.
- So: the existing live objects (CLI-home volume, mirror volume, Role, mirror CronJob, login pods) **stay exactly as they are**, and their
  YAML stays in `deploy/` as the declared copy. Adopting them into Terraform has no benefit now and a real risk; it is deferred.
- If the owner later wants it: a separate small stack that never declares the cluster, or first prove a plan with zero change to
  the cluster module; **import, never create**; volumes with `prevent_destroy` and `ignore_changes`; the mirror CronJob with
  `suspend = true` (live is suspended by hand and not in the YAML); login pods with `ignore_changes` on replicas and image (amctl scales
  them); `wait_until_bound = false`; `kubernetes_cron_job_v1` instead of `kubernetes_manifest`. The Role binds `am-backend-sa`
  (already in Terraform), so only the Role and RoleBinding are new, not a "worker service account".

**C2. Volume model first.** Live has one shared volume `am-dev-agent-cli-home` (5Gi, class `standard`). The per-CLI volumes in
`deploy/dev-cli-worker.yaml` do not exist in the cluster. `job_manifest.py:182-188` mounts `<volume>-<cli>` for every CLI except Claude,
so a Job for Cursor, Codex or Antigravity may sit in Pending today (pre-existing; checked first in A9). Recommended: keep the one shared
volume. If per-CLI volumes are wanted later, create them empty and copy logins over (owner, file names only) before moving any consumer.
The gateway "sees only cursor and antigravity" goal (A6) needs a **code change** (a separate home per backend), not config; it is its own
task and needs approval.

**C3. Do not reuse `central-build-publish-contabo.yml` for the worker, gateway or login-pod images (replaces 14.7 workflow item 1).**
**Confirmed:** that workflow also runs `auto-sync-preprod`, `contabo-dev`, `contabo-preprod`, `contabo-prod`, `contabo-dr` and
`notify-dev-agent-ci`, all with the image name as the Argo service name. For images that are not Argo apps these would fail or act, and
a failure notice starts a dev-agent session. This also conflicts with "deploy to dev is local only". Use a small build-and-push-only job for
those images instead. The gateway Dockerfile has `ARG BASE` with no default and the central build cannot pass it, so give it a default.

**C4. The worker image is not a Helm service.** Its entrypoint is a one-shot (`run_session`), so as a Deployment it would crash-loop. The API
finds it through the Vault value `DEV_AGENT_WORKER_IMAGE`. A worker "deploy" is: build and push, the owner changes that Vault value, restart
the API. Rollback: set the old value back. `deploy/worker/` therefore holds the Dockerfile and notes, not a Helm service.

**C5. `direct-deploy.yml` guards. SUPERSEDED 2026-12-31 (14.13): `direct-deploy.yml` is not extended, so there is nothing to guard.** A workflow choice list cannot differ per service, so add a step that refuses `prod` for the gateway
and worker and fails on an unknown service (no fallback to `.`). The gateway has only `values.dev.yaml`, and a missing env file is only a
warning in `central-deploy.yml`, so a preprod run would deploy it with no ingress and no Vault mapping. New services also need their own
GitHub Environments (not checked).

**C6. CI paths and images.** Do not add `deploy/**` to the API filters (every YAML edit would rebuild and republish the API). Use per-image
filters. `.dockerignore` excludes `deploy/`, `docs/` and `tests/`, so nothing under `deploy/` can be `COPY`ed. CI-built images have an
empty skills catalog (Dockerfile comment), unlike the laptop-built live images: a test row checks this.

**C7. Preprod files stay.** `mirror.yaml`, `worker-rbac.yaml`, `preprod-cli-worker.yaml` and `preprod-workspace.yaml` are the preprod
copies and the only declared copy of them. They are not touched and not part of the dev work.

**C8. Names and references that must keep working.** Keep every live name: Deployments `am-dev-agent-cli-worker-<cli>`, the volumes,
Secret `am-dev-agent-worker-secrets`, the mirror CronJob, the Role. amctl tests hard-code `am-dev-agent-cli-worker-cursor`,
`am-dev-agent-dev` and `am-dev-agent-llm-gateway-dev`. Files that point at paths: `evals/README.md`, `deploy/dev-eval-job.yaml`,
`job_manifest.py` (comment), `docs/worker-clis/LOGINS.md` and `PLAN.md`, `DEPLOY.md`, `llm-gateway.Dockerfile` (comment),
`deploy/gateway/.am.yaml` (`../llm-gateway.Dockerfile`), `cli-setup.Dockerfile` (`../amctl`), `scripts/rollout_rules_image.ps1`.
Rule: a moved file leaves its old copy in place; docs switch to the new path only after it is verified.

**C9. Branches are simpler than 14.9 implied.** Against the worker branch, `feature/session-resume` has only one commit of its own
(`e7fd234`, the Vault MCP token). The conflicts would come from uncommitted edits in `registry.py`, `runtime.py` and `app.py`. The gateway
depends only on four helpers that exist on both sides. So Stage 0 step 4.3 becomes: commit both, cherry-pick `e7fd234`, move the gateway files
onto the `master`-based branch.

**C10. Safe order (replaces the step list in 14.7), each step with a rollback.**
0. Stage 0: commit everything (14.9). Record live image tags and Helm revisions. Rollback: none needed (adds only).
1. Owner backs up the logins volume off-cluster (contents never in chat). Rollback: restore from the copy.
2. Copy files into `deploy/worker/` and `deploy/cli-login/`; keep every old file. Rollback: delete the copies.
3. Give the gateway Dockerfile a default for `BASE`. Rollback: revert the file.
4. Cluster pieces: **no change** (C1). Terraform adoption only if the owner asks later, by the safe rules in C1.
5. Phase A (14.8) plus three rows: login file names and times unchanged before and after; a gateway chat and a Claude session before and
   after any infra step; the Cursor, Codex and Antigravity volume question from C2 answered. Rollback: `helm rollback` on dev (amctl allows it).
6. Phase B with the corrections C3 and C6 (build and push only; no GitHub deploy, see 14.13). Rollback: revert the workflow commit on the feature branch.
7. Only after a stated period of working, the owner decides about removing any old copy.

**Never deleted or recreated by any step:** volume `am-dev-agent-cli-home` and the logins on it; volumes `am-dev-agent-mirror` and
`am-dev-agent-eval-results`; Secrets `am-dev-agent-worker-secrets` and the `*-synced-secrets`; Vault keys `LLM_GATEWAY_KEY` and
`DEV_AGENT_WORKER_IMAGE`; the Kind cluster; every existing `deploy/*.yaml`.

**Not verified:** that the images `am-dev-agent-worker:latest` and `am-dev-agent-cli:local-amctl-rules` exist in ghcr (the second is a laptop
tag; the suspended mirror CronJob fits a missing image); which volume each login Deployment mounts; the storage class reclaim policy; the live
Role and RoleBinding (403 for the hub); `AM_GITHUB_PAT` for amctl; the GitHub Environments; runner labels (`central-deploy.yml` uses
`dev`/`preprod`/`vps-prod`, the deploy rule says `vps-nonprod`); whether the API's own Argo apps work today.

### 14.11 The architecture lives in `am-architecture`, not in a draw.io file (PROPOSED)

Owner 2026-12-30: no `architecture.drawio` in this pack. Change the design inside the `am-architecture` repo instead, and check it first
so the two stay aligned.

**What I checked (read only)**
- Local clone of `am-architecture` (branch `main`, no uncommitted files) and the remote on GitHub through the hub's GitHub tool:
  `packs/am-dev-agent/meta.json` exists on `main` with the same pin as local (`sourceCommit 1abb073`, branch
  `feature/shared-state-workers`, evidence `local`).
- The hub's GitHub tools only **read**. So the edits are local files on a feature branch in `am-architecture`, and the owner pushes or
  opens the PR. I cannot write to GitHub through the hub.
- GitNexus has 19 repos indexed (all dated 2026-12-09) and **`am-dev-agent` is not one of them**, so there is no code-graph evidence.
  The pack's own rule already is evidence `local`: drawn from a checkout at a pinned commit.

**How the pack works (`AGENTS.md`, `natives/README.md`, `docs/superpowers/plans/2026-12-18-update-am-dev-agent-pack.md`)**
- `packs/am-dev-agent` has 12 layers. The small `natives/*.json` files are the sources. The HTML is generated by `archify finalize`
  and is **never hand-edited**. Pages and the hub are made by `python tools/render_pack.py --id am-dev-agent` and
  `python tools/render_hub.py`. First run `pwsh tools/install-dev-tools.ps1` (installs Archify under `.tools/`).
- Style is claymorphism. Shared chrome lives only under `shared/`; nothing is copied into the pack. `01-ui` must not invent anything.
  No secrets. Solid arrows are what the code does; dashed arrows are optional or not built yet.

**Alignment check: what the pack says today and what this design needs**

| Topic | Pack today | Change needed |
|---|---|---|
| CLIs | Claude Code, Codex, agy (`02-flow`, `05-integrations`, `meta.json`) | add Cursor (`cursor-agent`); Claude shown as off by default for the gateway |
| LLM gateway | not there | new layer 13 (below) |
| CLI-home volume (logins and skills) | not there; `04-db` shows only the mirror volume | add it to `04-db`, `05` and `12`, with the one-node (ReadWriteOnce) note |
| Skills and MCP | `05` says the Hub is "not wired to the CLIs" and "no CLI has an MCP config yet" | the login pod runs `am ai sync` into the CLI home (`cli-setup.Dockerfile`); check this in code, then update the card |
| Logins | "on the PVC, not in Vault" (true today) | keep until the Vault restore point is built; never draw an unbuilt thing as a solid arrow |
| Dry run | "dev and preprod still run with `DEV_AGENT_CODING_DRY_RUN=1`" | my test row A9 assumes real CLI runs: check it, and the owner switches dry run off in dev for that test |
| Mirror setting | gap: Helm sets `DEV_AGENT_MIRROR_CLAIM`, code reads `DEV_AGENT_MIRROR_PVC` | check on `develop`; it affects whether Jobs get the mirror volume (see C2) |
| Mirror CronJob | `08` shows a refresh every 10 minutes | live dev copy is suspended by hand: add a note |
| Evidence note | "source branch not yet merged to the default branch" | it was merged to `master` (PR #12): update `meta.json` notes, `natives/README.md` and the pin |

**Proposed pack changes (small)**
1. Edit the JSON for layers 02, 04, 05, 08 and 12 as in the table.
2. New **layer 13, LLM gateway**: mkt agent, then LiteLLM, then the gateway, then the CLIs (Cursor, agy; Claude off). Cards: key check
   (401), daily cap (429), login needed (503), cool-down and fall-through, fallback to the paid LiteLLM route. Honest gaps: the LiteLLM
   route is not added yet; the start-up self-test spends calls; the gateway shares the CLI-home volume.
3. Optional **layer 14, login and skills feed**: login pod, amctl sync, the Vault restore point (dashed until built), the volume model.
4. `meta.json`: layers, cta, notes, `sourceCommit`, `sourceBranch`. Placeholder icons are reused, as the earlier pack update did.
5. Regenerate with Archify finalize, render, check every `cta` and `layers[].native` path exists, run the secret scan, check that other
   packs and `site/index.html` changed only for this card. One commit on a new branch in `am-architecture`
   (suggested `feature/dev-agent-llm-gateway-pack`). Not pushed.

**Order:** the pack pins a source commit, so it is updated **after** Stage 0 and **before** any dev-agent work (order set in 14.12), pinned to the `develop` head after the merge.
What is not built yet is drawn dashed as "planned", and the pack is re-pinned after the build. Until
something is built and verified it is drawn dashed, or listed under "Honest gaps". The amctl catalog skill `am-archify-present` must stay
aligned with the repo copy (not changed here).

**Not verified:** that the Archify tools install and run on this laptop (`.tools/` is git-ignored and needs the install script); that
Archify supports the sequence layout I want for layer 13; the code behind the table rows marked "check".

### 14.12 Order and the owner's gates (owner, 2026-12-30) (PROPOSED)

This is the single order for everything in section 14. It overrides any other order written above. **Nothing in a later step starts until
the owner has confirmed the gate before it.** A gate is a stop: I report, then wait for the owner's own message.

| Step | What happens | Stops at |
|---|---|---|
| 0 | Start signal: the owner sends `design approved` (needed because Stage 0 changes files in worktrees) | |
| 1 | **Stage 0, merge part (14.9 steps 1 to 5):** snapshot, commit by path, create `develop` from `master`, merge each worktree branch into `develop` one at a time with targeted tests. Conflicts are shown, never resolved silently. Push `develop` only with the owner's approval, no force | **GATE 1: owner confirms the merge by hand** (looks at `develop` and the test results) |
| 2 | **Clean up the workspace**, only after GATE 1 is a yes. Remove each listed worktree folder with plain `git worktree remove` (no `--force`), and only when its branch is fully inside `develop`, its folder has no uncommitted files, and a snapshot exists. The list goes to the owner first and the owner confirms it | |
| 3 | **`am-architecture` check and update (14.11):** new branch from `main`, check the pack against the merged code on `develop`, update the layers, render, secret scan, commit. Not pushed | **GATE 2: owner reviews the `am-architecture` change** (rendered pages and diff); changes requested go back into step 3 |
| 4 | **Dev-agent work** starts only after GATE 2 is a yes: new branch and worktree from `develop`, then 14.7 (layout and workflows) and 14.8 (Phase A with amctl, then Phase B with the workflows), plus the open gateway items (LiteLLM route, mkt test) | owner reviews before any merge to the default branch |

**Rules for the clean-up in step 2**
- Branches are not deleted, only the worktree folders. Deleting a branch is a separate yes from the owner.
- The main `am-dev-agent` folder is not removed. It can be switched to `develop` once the owner agrees.
- A worktree that is still dirty, or whose branch is not fully inside `develop`, is left alone and reported.
- The snapshot folder from Stage 0 step 1 is kept until the owner says it can go.
- Worktrees and folders of other repos are not touched.

**What the gates mean for the earlier sections:** the folder moves, workflow changes, Terraform questions, Vault restore point, test
Phase A and Phase B all belong to step 4, so none of it starts before GATE 2. The pack text in 14.11 is written before the build, so it
shows planned parts dashed and is re-pinned afterwards.

### 14.13 Owner decision 2026-12-31: dev deploys are always amctl + Helm (DECIDED)

- The deploy path to dev is **always** `am deploy --env dev --via helm` (amctl, from the laptop, `--skip-build --tag <tag>`). No gitops, no GitHub deploy.
- So `direct-deploy.yml` is **not extended**: no gateway, no worker, no working-directory switch, no guard step (C5 is superseded). The PR that added them was reverted.
- GitHub Actions only **builds and pushes** images (`ci-<sha7>` tags, never `:latest`) and runs the tests. A CI image reaches dev only when someone runs amctl with its tag (B2) or the owner sets the Vault worker value (B3).
- The worker is still not a Helm service (C4): its "deploy" is the Vault value `DEV_AGENT_WORKER_IMAGE`.
- Phase B rows B2, B3, B5 and the Phase B step list were rewritten to match. Still open for B1: the owner gives this repo Write access on the two ghcr packages.
