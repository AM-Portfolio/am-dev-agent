# Dev deploy notes: CLI workers and the LLM gateway

Written 2026-12-30 from the live dev cluster (read through the MCP hub) and the repo worktrees.
Read this first so the next session does not have to rediscover the setup.

## 1. What already exists in dev (`am-apps-dev`)

| Thing | State on 2026-12-30 |
|---|---|
| 4 login pods `am-dev-agent-cli-worker-{claude,codex,antigravity,cursor}` | exist, **replicas 0**. Each runs `sleep infinity` after syncing skills/rules. They are places to sign in, not services |
| Image `ghcr.io/am-portfolio/am-dev-agent/am-dev-agent-cli:local-amctl-rules` | holds the CLIs (`claude`, `codex`, `agy`, `cursor-agent`) plus amctl |
| One login volume `am-dev-agent-cli-home` (5Gi, RWO) | **all four pods mount this same volume**, so all logins share one `/home/node` |
| Other volumes `am-dev-agent-mirror` (10Gi), `am-dev-agent-eval-results` | exist, unrelated to the gateway |
| `am-dev-agent-dev` (the API) | replicas 1 since 2026-12-30 but `ErrImagePull` (image `local-pool-12251800` not in ghcr) and Vault 403 on `temporal_TEMPORAL_HOST` |

Live manifests were applied by hand with kubectl (the `last-applied-configuration` annotation shows it); they are
**not** Helm releases, so `am deploy` cannot scale or change them.

## 2. Where the repo files are (not on the current branch)

The folder `am-dev-agent` is on `feature/session-resume` and only has `deploy/preprod-*.yaml`. The dev files are on
unmerged branches, visible as sibling worktrees. Most complete: `am-dev-agent-wt-worker-names`
(branch `feature/worker-cli-names`):

| File (in that worktree) | What it is |
|---|---|
| `deploy/dev-cli-worker.yaml` | the 4 login pods, **one volume per CLI** (`am-dev-agent-cli-home`, `-codex`, `-antigravity`, `-cursor`). NEWER than what is live (live shares one volume) |
| `deploy/cli-setup.Dockerfile` | builds `…-cli:local-amctl-rules` from a base worker image plus amctl (`--build-arg BASE=…`, context `../amctl`) |
| `Dockerfile.worker` | the base worker image with the CLIs installed |
| `deploy/dev-worker-rbac.yaml`, `dev-mirror.yaml`, `dev-eval-job.yaml` | RBAC for session Jobs, repo mirror, eval job |
| `docs/worker-clis/LOGINS.md`, `cli-login-pod.yaml` | how to sign each CLI in |

Decision still open: merge that branch, or keep the live single-volume setup. The gateway manifest below follows the
**live** setup (one shared volume). If the per-CLI volumes are adopted, mount each at its own path and set
`HOME` per backend (needs a small code change: per-backend `HOME` in `service._child_env`).

## 3. Signing a CLI in (from LOGINS.md)

`kubectl exec` fails on this cluster (`Upgrade request required`), so go through the Kind node. The pod must be
scaled to 1 first (owner, with their kubeconfig; agents here cannot scale):

```powershell
docker exec -it am-dev-apps-control-plane sh -c 'crictl exec -it $(crictl ps -q --name cli-cursor) env NO_OPEN_BROWSER=1 cursor-agent login'
docker exec -it am-dev-apps-control-plane sh -c 'crictl exec -it $(crictl ps -q --name cli-antigravity) agy login --no-browser'
docker exec -it am-dev-apps-control-plane sh -c 'crictl exec -it $(crictl ps -q --name cli-codex) codex login --device-auth'
```

LOGINS.md says Claude Code was already signed in. Use accounts made for this: every run shares the login.
Check Antigravity with `agy login --status`.

## 4. The gateway (new, built 2026-12-30)

| Piece | Path |
|---|---|
| Code | `src/am_dev_agent/features/llm_gateway/` (routes at `/v1/llm/*`, `standalone.py` for the CLI pod) |
| Tests | `tests/features/test_llm_gateway.py` (25 passed; fake CLIs, no real login) |
| Image recipe | `deploy/llm-gateway.Dockerfile` (base = the CLI worker image) |
| Dev manifest | `deploy/dev-llm-gateway.yaml` (Service + Deployment, mounts `am-dev-agent-cli-home`, no Ingress) |
| In-cluster address | `http://am-dev-agent-llm-gateway.am-apps-dev.svc.cluster.local:8095/v1/llm` |

Not done yet (needs the owner):
1. **Gateway key.** Create a random key in Vault (suggest `apps/dev/services/am-dev-agent`, key `gateway_key`), then create the Secret the
   manifest reads: `am-dev-agent-llm-gateway`, key `gateway-key`. No agent writes secrets.
2. **Build and push the image.** `docker build -f deploy/llm-gateway.Dockerfile --build-arg BASE=ghcr.io/am-portfolio/am-dev-agent/am-dev-agent-cli:local-amctl-rules -t ghcr.io/am-portfolio/am-dev-agent/am-dev-agent-llm-gateway:<tag> .`
   then `docker push` (docker's saved login works; `am deploy`'s ghcr login does not). Put the tag into the manifest.
3. **Sign in** Cursor and Antigravity (section 3), with the login pods scaled to 1 only while signing in.
4. **Apply** `deploy/dev-llm-gateway.yaml` with the owner's kubeconfig. The login pods and the gateway can share the
   volume (single Kind node) but avoid logging in and serving at the same time.
5. **LiteLLM route.** Add model `cli-auto` with the address above and the gateway key, plus `fallbacks` to a paid route that has credit.
6. **Check:** `GET /v1/llm/health` (with the key) shows each CLI; send one `cli-auto` chat call; then run the mkt flow test.

## 5. Facts to remember

- Agents here must not use kubeconfig files directly; hub tools are read-only for Kubernetes.
- `am deploy` cannot reach ghcr (token denied). Use local `docker build` + `docker push`, then `--skip-build --tag`.
- `local-*` image tags are not in ghcr unless pushed by hand. `am deploy` forces `pullPolicy: Always`, which then fails.
- Claude's subscription is off by default in the gateway (Anthropic terms). Cursor/Antigravity terms still unconfirmed.

## 6. Stuck Helm release (happened 2026-12-30)

Symptom: `am deploy` ends with `UPGRADE FAILED: another operation (install/upgrade/rollback) is in progress`.
Cause: an earlier `am deploy` for `am-dev-agent-dev` was stopped mid-run, so the release is stuck in `pending-upgrade`
(helm rev 19 on 2026-12-30; rev 18 is the last good one and came from the `worker-names` worktree values).
Do not stop `am deploy` while it runs its Helm step.

Fix (owner, own kubeconfig; agents here cannot): roll the release back to the last good revision
(`helm rollback am-dev-agent-dev 18 -n am-apps-dev`), or delete the Helm release secret of the pending revision
(`sh.helm.release.v1.am-dev-agent-dev.v19`) and retry.

Then deploy from the worktree (image already pushed):
`cd am-dev-agent-wt-worker-names; am deploy --env dev --via helm --skip-build --tag local-worker-names-1 --context dev --namespace am-apps-dev -U`

Why the worktree and not the main folder: its `helm/values.dev.yaml` sets the Vault role `am-backend-role-dev` and auth path
`auth/jwt-nonprod`, plus Postgres/Redis paths and the mirror volume. The main folder's values lack them, which is what
caused `permission denied` on the Vault mount when those values were applied.

Image pushed 2026-12-30: `ghcr.io/am-portfolio/am-dev-agent/am-dev-agent:local-worker-names-1`
(digest sha256:3038585063bc631f0bfebdb3ca9c6317e8164962880b88d7fc8be78c955a2a3a, built from the worktree incl. its uncommitted work).
The older `local-pool-12251800` exists only on the laptop (no Cursor adapter) and was never pushed.

## Live in dev (2026-12-30)

- Deployed as its own Helm release `am-dev-agent-llm-gateway-dev` in `am-apps-dev`, image `am-dev-agent-llm-gateway:gw-2`, from `deploy/gateway/` (`.am.yaml` + `helm/`). The raw `deploy/dev-llm-gateway.yaml` was removed.
- In-cluster address: `http://am-dev-agent-llm-gateway.am-apps-dev.svc.cluster.local:8095/v1/llm` (no ingress).
- Bearer key: Vault key `LLM_GATEWAY_KEY` (`apps/data/dev/services/am-dev-agent`), mapped to `DEV_AGENT_GATEWAY_KEY` in `deploy/gateway/helm/vault-mappings.yaml`. Use 32+ random characters; shorter keys are refused with 503 "too weak". Do NOT map `DEV_AGENT_WORKER_SECRET`: it holds the name of a Kubernetes Secret, not a password, so the key would be guessable.
- After changing the key in Vault, scale the gateway to 0 and back to 1 (`am creds kubeconfig exec --env dev -- kubectl scale deploy/am-dev-agent-llm-gateway --replicas=0 -n am-apps-dev`, then `=1`). A rolling update keeps the old synced secret.
- Shares the login volume `am-dev-agent-cli-home` with the CLI worker pods.
- Build: `docker build -f deploy/llm-gateway.Dockerfile --build-arg BASE=<cli image> ...`. The base image sets its own ENTRYPOINT, so the Dockerfile resets it (`ENTRYPOINT []`); without that the pod crash-loops with "No module named am_dev_agent.worker.run_session".
- Do not stop `am deploy` mid-install: a first install is left `pending-install` and cannot be rolled back. Clear it with `am creds kubeconfig exec --env dev -- helm uninstall <release>-dev -n <ns>` (amctl allows this on dev/preprod only), then deploy again.
- Still manual: sign in Cursor and Antigravity (`docs/worker-clis/LOGINS.md`), then add the LiteLLM route.

## Public HTTPS (2026-12-30)

- Works now with the owner's key: `https://am-dev.asrax.in/v1/llm/...` and `https://llm-dev.asrax.in/v1/llm/...` (both HTTP 200 on `/chat/completions`). Without a key, or with a wrong one, both answer 401 "invalid gateway key".
- `llm-dev.asrax.in` resolves now, but the record and tunnel route were not created by the agent (no Cloudflare token). If it has to be recreated: CNAME `llm-dev` -> `d652365f-bdb2-4382-a4e1-28b628bcf5d3.cfargotunnel.com` (proxied), and a public hostname on `asrax-dev-tunnel` -> `http://traefik.infra.svc.cluster.local:80`. The hub's Cloudflare tools are list-only; Terraform (`am-infra-automation/terraform/kind-fleet/dev/edge`, `"llm"` in `https_names`) needs a Cloudflare token.
- Image now `gw-7` (release revision 9). Start-up self-test is on in dev (`DEV_AGENT_GATEWAY_SELFTEST=1`) and spends about one call per CLI per start.

## GitHub workflows (Phase B, on a feature branch until the runs pass)

- `am-dev-agent.yml` picks the images a change touches (`scripts/ci_changed_images.py`): a YAML edit under `deploy/gateway/` rebuilds nothing; `src/**` rebuilds all three.
- API image: unchanged, through the shared pipeline. Worker and gateway images: small build-and-push jobs, tag `ci-<sha7>` only, never `:latest`. Pull requests build but do not push.
- The gateway builds on the **worker image built in the same job** (it has the four CLIs). `worker:latest` predates the CLIs and the laptop-built `…-cli:local-amctl-rules` is not in ghcr, so neither can be a base. The job checks `cursor-agent` and `agy` are in the image before it pushes. Lesson (2026-12-31): the first CI gateway image used `worker:latest`, was deployed to dev, its startup self-test said "CLI not found", and it was rolled back to `gw-7`.
- Login-pod image: manual run only (`build_login_image`), amctl checked out with the secret `AM_GITHUB_PAT`; if the secret is missing the job stops with a clear message and the laptop build stays the fallback.
- Dev deploys are always `am deploy --env dev --via helm --skip-build --tag <tag>` from amctl; `direct-deploy.yml` is not extended. A CI-built image reaches dev only when someone deploys its tag this way. The worker is a Job image, switched by the Vault value `DEV_AGENT_WORKER_IMAGE`.
- Not verified until run: pushing to the existing ghcr packages with the workflow token (a package made by a laptop push may need the repo added under the package's access settings).
