# TODO: CLI LLM gateway (waiting for "design approved")

Nothing below is started. Code stays untouched until the user sends `design approved`.

## Design (docs only)
- [x] PLAN.md draft with cost comparison
- [x] User answers PLAN.md section 11 (defaults accepted: Cursor, Antigravity, Claude off, 50/day, inside am-dev-agent)
- [x] Replaced by the `am-architecture` pack update (PLAN 14.11): no draw.io in this pack
- [ ] Measure real token use of mkt `finalize` (Langfuse) to firm up the cost table
- [ ] Confirm vendor terms in writing for subscription use (Claude, Codex, Cursor, Antigravity)
- [x] User review of PLAN.md and TODO.md
- [x] User sends `design approved` (2026-12-30)

- [x] Owner decision recorded: subscriptions first, LiteLLM fallback

## Unblock first (needed: it is also the fallback; needs a yes)
- [ ] Switch `MKT_LLM_MODEL` to a LiteLLM route with credit, run the one-flow dev test
- [ ] OR top up Together AI / add OpenRouter provider in LiteLLM

## Prereqs in dev
- [x] Fix `am-dev-agent-dev` image: stale. The live API runs `local-worker-names-1`, which is in ghcr (checked 2026-12-31)
- [ ] Fix Vault 403 on `temporal_TEMPORAL_HOST` for the dev-agent role (needs Vault access)
- [ ] Decide how workers are scaled (they are plain Deployments, not Helm)

## Build (after approval)
- [x] `features/llm_gateway/` routes, auth, queue and limits (mounted at /v1/llm, not in the ingress)
- [x] One adapter per approved backend (cursor, antigravity, claude off by default), fake-CLI unit tests: 24 passed
- [x] Gateway key: owner saved a random 48-char key as Vault `LLM_GATEWAY_KEY`; works on am-dev and llm-dev (2026-12-30)
- [x] Helm service `deploy/gateway/` + `deploy/llm-gateway.Dockerfile` + `standalone.py` (replaced the raw manifest); live in dev, image gw-7
- [x] Tests: 30 passed (`tests/features/test_llm_gateway.py`)
- [x] Level 1 fallback: backend order, cool-down and daily cap per backend, `/metrics`
- [ ] LiteLLM route for the gateway plus `fallbacks` to the paid route (config owner to confirm)
- [ ] Test: force a cap on the fake CLI, confirm the call lands on the paid route
- [x] Dev: Cursor and Antigravity signed in, `/health` ok, real chat answered through both public hosts
- [ ] Dev: 5-call mkt test through LiteLLM
- [ ] REPORT.md only after the above pass

## Section 14 proposal (waiting for a new `design approved`; docs only until then)
- [x] Check which login volumes are live in dev (one shared vs one per CLI); list login file names only (one shared volume, read 2026-12-31)
- [ ] Back up each CLI login folder before any move
- [x] Join `feature/session-resume` and `feature/worker-cli-names`; one worker image, CLI by env (Stage 0, PRs 13-15)
- [ ] Gateway mounts only cursor + antigravity logins, no skills/MCP files
- [ ] Vault restore point per CLI (owner runs the copy) + periodic copy-back + restore-into-empty-home step
- [ ] One status check: login state and quota per CLI
- [ ] Remove or switch off the start-up self-test in dev once not needed
- [ ] Offer `am-code-review` checklist (offered in the report; PRs #16, #17 and amctl#15 are open)

## ORDER AND GATES (14.12): each gate is a stop; the owner confirms by hand before the next step
- [x] Step 0: owner sends `design approved`
- [x] Step 1: Stage 0 below (snapshot, commit, `develop`, merge one by one, targeted tests; push `develop` only with approval)
- [x] **GATE 1: owner confirms the merge by hand**
- [x] Step 2: list the worktrees to remove; owner confirms the list; `git worktree remove` without `--force`; only fully merged, clean, snapshotted ones; keep branches and the snapshot
- [x] Step 3: `am-architecture` check and update (section "Architecture in `am-architecture`" below); commit, no push (PR #6)
- [x] **GATE 2: owner reviews the `am-architecture` change** (PR #6 merged)
- [ ] Step 4: dev-agent work (everything under 14.7, 14.8, the review corrections and the open gateway items) starts only now (IN PROGRESS: PRs #16 and #17)

## Stage 0 (14.9): commit everything and bring it together on `develop`, before any new development
- [ ] Owner answers: branch name for deploy/CI (`master` vs `main`); keep `feature/skill-profiles-router`?; confirm the 71 files in `daily-metrics`
- [x] Snapshot every dirty worktree (diff + status + new-file list) outside the repos
- [x] Commit by path in each worktree (gateway separate from the other 26-file work); secret scan each diff; no `git add -A`
- [x] Create `develop` from `origin/master` (no `develop` exists; the default branch is `master`)
- [x] Merge into `develop` one at a time: worker-cli-names, then daily-metrics, agent-usage, mirror-missing, merge-persist, then session-resume (gateway); targeted tests after each; stop on conflicts (PRs 13, 14, 15)
- [x] Read what `am-dev-agent.yml` does on a push to `develop` (publish? preprod sync?) before pushing
- [x] Push `develop` (owner approves, no force)
- [x] New branch and worktree from `develop` for the monorepo work
- [ ] Commit (not push) the other repos' changes on their own feature branches (amctl DONE: PR amctl#15; the rest are not mine, owner decides): am-infra-automation (owner decides about `main.tf`), asrax-studio, am-mkt-agents

## Architecture in `am-architecture` (14.11): step 3, after GATE 1 and before any dev-agent work; wait for GATE 2
- [x] Branch `feature/dev-agent-llm-gateway-pack` in `am-architecture` (from `main`); run `pwsh tools/install-dev-tools.ps1` first (PR #6, merged)
- [x] Check in code before drawing: CLI-home mount and `am ai sync` feed, dry-run flag in dev, `DEV_AGENT_MIRROR_CLAIM` vs `DEV_AGENT_MIRROR_PVC`, Cursor adapter (PR #6, merged)
- [x] Edit natives JSON for layers 02, 04, 05, 08, 12 (Cursor, CLI-home volume, mirror CronJob note, evidence note); never hand-edit the HTML (PR #6, merged)
- [x] New layer 13 LLM gateway (and optional layer 14 login and skills feed); unbuilt parts dashed or under "Honest gaps" (PR #6, merged)
- [x] `meta.json`: layers, cta, notes, `sourceCommit` pinned to the `develop` head, `sourceBranch` (PR #6, merged)
- [x] `archify finalize`, `render_pack.py --id am-dev-agent`, `render_hub.py`; check all `cta` and `native` paths exist; other packs unchanged (PR #6, merged)
- [x] Secret scan, one commit, no push (the hub's GitHub tools are read-only; owner pushes or opens the PR) (PR #6, merged)

## Review corrections (14.10): these override the 14.7 items below where they differ
- [x] Existing live cluster objects stay as they are; NO Terraform adoption now (the `dev/apps` stack can replace the cluster) (nothing in the cluster was applied or changed by file)
- [x] Volume model: keep one shared `am-dev-agent-cli-home`; check why `job_manifest.py` mounts `<volume>-<cli>` for non-Claude CLIs (PR #16)
- [x] No `central-build-publish-contabo.yml` for worker, gateway, login-pod images: a build-and-push-only job; give gateway `ARG BASE` a default (PR #17; the gateway base is now passed by CI, no default)
- [x] Worker deploy = build, push, owner changes Vault `DEV_AGENT_WORKER_IMAGE`, restart API (rollback: old value) (deploy/worker/README.md; image layout-1 pushed)
- [x] ~~`direct-deploy.yml` guards~~ dropped 2026-12-31: dev deploys are always amctl + Helm; `direct-deploy.yml` is not extended (PLAN 14.13)
- [x] Per-image CI path filters, not `deploy/**` on the API (PR #17)
- [x] Check the empty skills catalog in CI images: the worker image has no skills baked in (0 SKILL.md files); session Jobs get them from the shared login volume, so this is fine
- [ ] Owner backs up the logins volume before any infra step; login file names and times unchanged before and after
- [x] Preprod YAML files stay untouched; amctl tests keep their live names
- [ ] Gateway "only cursor and antigravity logins" = code change (home per backend), own task, needs approval

## Section 14.7: one repo, folder per piece, GitHub deploy (waiting for `design approved`)
- [x] Decision: RBAC, volumes, mirror refresher and login pods live in `am-infra-automation` (dev `apps` stack). `am-infra` is not used.
- [x] Decision: CI may check out `amctl` (pinned `amctl_ref`, `AM_GITHUB_PAT`) to build the login-pod image, on demand only
- [ ] Check `AM_GITHUB_PAT` exists for this repo and can read `amctl`; else keep building that image on the laptop
- [x] Join the two branches, then create `deploy/worker/` and `deploy/cli-login/` (git moves, no code change) (PR #16)
- [ ] `am-infra-automation` (own branch): RBAC, CLI-home and mirror volumes, mirror refresher, login pods at 0 replicas; owner reviews plan, applies with `-target`. CHECKED 2026-12-31: DEFERRED on purpose (PLAN C1), nothing written. Read: nothing for these objects exists in the repo (no Terraform for them); `dev/apps/main.tf:30-34` says `node_shape = "split"` replaces an existing one-node Kind, and `-target` does not isolate it (namespaces depend on the cluster module), so a mistake loses every volume incl. the CLI logins and the mirror; state is a local file with no lock. The live objects stay as they are and their YAML stays in `deploy/`. If you want it later: own small stack that never declares the cluster, import never create, `prevent_destroy`, mirror CronJob `suspend = true`, login pods `ignore_changes` on replicas/image. The repo's working copy also holds ~19 uncommitted edits that are not mine.
- [x] Keep the old worker/mirror/RBAC YAML in `am-dev-agent/deploy/`; nothing is deleted without the owner's explicit yes (nothing deleted)
- [x] `am-dev-agent.yml`: on-demand job for the login-pod image (checkout amctl at `amctl_ref`) (PR #17, not run yet)
- [ ] Decide the deploy/CI branch name: the repo default is `master`; `.am.yaml` and workflows say `main` (do not change the gateway's `ref: master`)
- [x] `am-dev-agent.yml`: build-and-push jobs for worker and gateway, per-image path rules (PR #17; push to ghcr waits for package Write access)
- [x] ~~`direct-deploy.yml` gateway/worker services~~ dropped 2026-12-31 (PLAN 14.13)
- [x] Deploy the gateway from the CI-built image with amctl (`--skip-build --tag ci-9d4552a --context dev`): Helm revision 12; startup self-test cursor ok, antigravity ok. First try (ci-050e511, built on worker:latest) had no CLIs and was rolled back to gw-7 (revision 11). The Helm command line is not printed in the log, so the three values files are only confirmed by the dry run
- [ ] Do not merge to `main` before the CI run has finished

## Test plan 14.8 (Phase A first, Phase B only after every Phase A row passes)
Phase A: amctl, dev
- [x] A1 doctor + dry-run + values-only check for gateway and worker (doctor OK except the Argo 403, which does not apply to a Helm gateway)
- [x] A2 targeted unit tests (gateway, moved worker code, amctl)
- [x] Vault and API (2026-12-31, amctl + Vault token from ~/.asrax): `DEV_AGENT_WORKER_IMAGE` set to `…worker:layout-1` (Vault v15; old value `…worker:dev`, rollback = set it back); `DEV_AGENT_CLI_HOME_PVC` = `am-dev-agent-cli-home` verified; `DEV_AGENT_CODING_DRY_RUN` was already 0. API rebuilt from develop + PR #16 (catalog baked in), deployed with amctl as `local-layout-1` (Helm rev 22): start-up says `dry_run=False execution=remote`, health OK
- [ ] A3 infra stack applied by owner (-target): volumes, RBAC, mirror refresher, login pods at 0
- [x] A4 worker image deploys (2026-12-31): image `layout-1` pushed; Vault `DEV_AGENT_WORKER_IMAGE` now points to it; a real session Job pulled it (no ImagePullBackOff) and mounted the shared `am-dev-agent-cli-home` at `/home/node` and the mirror at `/mirror`
- [x] A5 gateway from its new folder: both hosts 401 without key; a real chat with the owner's key worked on `llm-dev.asrax.in` (model `cli-auto`, answered by cursor, HTTP 200). Latency 12.6 s and 19.6 s per call (connect 0.2 s), all of it inside the CLI. Cause not yet measured, see the latency item
- [x] Lean gateway HOME (`lean_home.py`, commit 59131df, image `ci-59131df`, gateway Helm rev 13): the CLI now runs in a small HOME with only the login files, no skills, rules or MCP config. Measured result: NO latency gain (25.0, 20.2, 20.5 s before-and-after were the same). Note: the pod still mounts the whole shared volume read-write, so the "pod sees only cursor+antigravity" part of A6 is only half done
- [x] Gateway latency, measured (2026-12-31). Pod log `cli call backend=cursor secs=…`: all time is inside the CLI. CLI start-up is ~4 s (a wrong `--model` fails in 3.8-4.3 s). With Cursor's default model (`auto`) calls took 19-25 s. With a fast model (`DEV_AGENT_GATEWAY_CURSOR_MODEL`) they took 9.8-17.3 s: `composer-2.5-fast` 17.0 / 13.8 / 9.9 s, `grok-4.7-low-fast` 17.3 / 14.5 / 9.8 / 10.9 s (same, so the model name matters little). Gateway Helm rev 17 runs `ci-92f10b9` with `grok-4.7-low-fast`. The floor is about 10 s: ~4 s start-up plus Cursor's own round trip, and it varies a lot between calls. Going lower needs a warm process pool (keep one CLI alive; bigger change, needs approval) or a direct API model through LiteLLM instead of a CLI. Not tried: agy `--effort low` for antigravity
- [ ] A6 gateway sees only cursor + antigravity logins, no skills/MCP
- [ ] A7 login pod: `am ai sync` + `check-mcp-skills.sh` per CLI
- [ ] A8 logins survive restarts
- [ ] A9 worker session end to end on each CLI. Cursor plan phase DONE (session `code-f801dca0195f`, 2026-12-31): Job ran 87 s, exit 0, Job pod Completed, status `coding_done`, plan PLAN.md + TODO.md pushed to branch `feature/a9-cursor-smoke-throwaway` (throwaway, not merged; delete only with the owner's yes). Antigravity plan phase DONE (session `code-72831f80cac6`, branch `feature/a9-antigravity-smoke-throwaway`, PLAN.md + TODO.md pushed). Claude plan phase DONE (session `code-6549b6405348`, branch `feature/a9-claude-smoke-throwaway`, pushed). Codex FAILED (sessions `code-a877acfc9645` and its auto-retry `code-8f3159dace1d`): the CLI exited with "Not logged in. Run `codex login`", so the Codex login on the shared volume is missing; the owner must log in once in the codex login pod, then I re-run. Not run: the code phase for any CLI (waits for plan approval). Cursor code phase is WAITING for a person to approve the plan in Jarvis or the API as an approver: the MCP approve call is refused on purpose ("design approval needs a person"), so I did not work around it. Notes: the mirror was ~3.5 days old and read-only for the worker, so it logged a lock-file permission error and used the stale mirror; the worker image has no `temporalio` (stub warning).
- [ ] Owner: approve plan of session `code-f801dca0195f` (Jarvis or API approver), then tell me to run the Cursor code phase and check the one-line README diff
- [x] API deployed with the new Job names (2026-12-31): image `local-am-names-1` (built from this branch, catalog baked in), amctl Helm revision 23, pod `am-dev-agent-dev-6fc46b4667-qgnnp` Running, health ok. Not yet seen in a real session (the Cursor code phase waits for approval)
- [x] Job names (2026-12-31): session, op and mirror Jobs now start with `am-dev-agent-` like the login pods, and no longer repeat `code` (`am-dev-agent-claude-code-<id>`, was `dev-agent-claude-code-code-<id>`); a plan whose CLI failed to run (e.g. Codex "Not logged in") is not retried, so one Job, not two. Tests updated. Takes effect when the API is rebuilt and deployed; finished Jobs remove themselves (TTL), nothing was deleted by hand
- [ ] Temporal (read through the hub, dev-agent-dev): 17 `CodingSessionWorkflow` runs are RUNNING since Dec 18 with only 2 events (started, task scheduled); the task queue `am-dev-agent-dev` shows no pollers, so nothing runs them. Session Jobs run without Temporal, so no session is blocked, but the open workflows pile up. Owner decides: start a Temporal worker, or turn the workflow start off
- [ ] A10 resume and lease (kill a Job mid-run, restart the same session, second session on the same repo)
- [ ] A11 Vault restore on an empty scratch volume (owner approves first)
- [ ] A12 dev agent uses gateway and worker together
Phase B: GitHub workflows, build and push only (no GitHub deploy)
- [x] Owner: give `am-dev-agent` Write under Manage Actions access on the ghcr packages (done 2026-12-31; CI push works)
- [x] B1 CI builds and pushes the worker and gateway images (run 52830437442 and gateway run 52834767882; the gateway job now also checks the CLIs). The API image still goes through the shared pipeline and was not run on this branch
- [ ] API image through the shared pipeline fails at the ghcr login ("denied", run 52843698133 on this branch; develop and other branches failed the same day, so it is not from these PRs). Owner: check the ghcr token the pipeline uses (`GHCR_TOKEN`) and the Manage Actions access of the `am-dev-agent` package. Dev still gets its API image from the laptop build + amctl, so nothing is blocked
- [x] B2 gateway to dev with amctl from the CI image (revision 12, self-test ok both CLIs, public hosts 401). Not verified: a chat with the real key (owner)
- [ ] B3 worker CI image: Vault `DEV_AGENT_WORKER_IMAGE` is set (laptop-built `layout-1`); still to do: point it at a CI tag (`ci-<sha7>`) and re-run one A9 session
- [ ] Mirror CronJob `am-dev-agent-mirror-refresh` is still suspended: amctl cannot patch CronJobs and it is not Helm-managed. Owner runs `kubectl patch cronjob am-dev-agent-mirror-refresh -n am-apps-dev -p '{"spec":{"suspend":false}}'`, or approves a reviewed amctl change
- [x] B4 checked (run 52841334250): secret `AM_GITHUB_PAT` exists (org level, all repos) but cannot read `AM-Portfolio/amctl` (checkout fails with an auth error) -> the login-pod image stays a laptop build until the owner gives that token read access to amctl
- [x] B5 no secrets in CI logs (runs 52830437442 and 52834767882: 0 secret-like lines); `direct-deploy.yml` unchanged
- [ ] B6 owner merges after B1-B5; rerun from `main`
- [ ] REPORT.md only after the rows above are run
