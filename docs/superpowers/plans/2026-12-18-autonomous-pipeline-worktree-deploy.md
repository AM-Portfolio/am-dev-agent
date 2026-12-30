# Autonomous Pipeline, External Worktrees, Deploy & P0/P1 Failure Queue Plan

**Goal:** Move worktrees outside repo directories, commit/push at every phase, support both Manual and Autonomous AI Bot modes through `plan → implement → test → review → pr → deploy`, notify users on PR/deploy, and auto-queue failed `main`/`develop` PRs & CI runs at `P0`/`P1`.

---

## 1. External Worktree Naming & Cleanup
- **Target:** `adapters/git_worktree/naming.py`, `adapters/git_worktree/manager.py`, `shared/config.py`.
- **Layout:** Create worktrees **outside** `<repo_root>` under `DEV_AGENT_WORKTREE_DIR` (default `<workspace_root>/.worktrees` or sibling `<workspace_root>/<repo>-<YYYYMMDD>-<feature>`).
- **Name format:** `<repo>-<YYYYMMDD>-<slug>` (e.g. `am-architecture-20261218-update-am-dev-agent`), keeping the main repo clean and making cleanup (`git worktree remove` + `git worktree prune`) trivial.

## 2. Commit & Push on Every Phase
- **Target:** `adapters/coding/registry.py` (`_on_cli_exit`), `worker/run_session.py` (`_finish`).
- **Behavior:** At the end of each stage (`plan`, `implement`, `test`, `review`), commit any dirty changes (`wip(<stage>): ...`) and push `origin/<branch>` (never `--force`, never `main`/`master`).
- Ensures zero lost work and allows mid-run inspection/verification at any point.

## 3. Two End-User Modes: Manual vs. Autonomous AI Bot
- **Manual (`autonomy="recommend"` / `"manual"`):**
  - Pauses at `plan` (`require_approval`) and on interactive `ask` prompts (`waiting_for_user`).
- **Autonomous AI Bot (`autonomy="autonomous"`):**
  - Never pauses at `plan` or interactive `ask`s (auto-picks recommended).
  - Runs continuously through `plan → implement → test → review → pr → deploy`.
  - Surfaces to humans only once all tests & review pass and the PR is raised (plus post-deploy status).

## 4. Extended Pipeline: `deploy` Stage & PR/Deploy Notifications
- **Target:** `adapters/workflow/{model,stages,validators,service}.py`, `adapters/merge/manager.py`.
- **Pipeline stages:** `plan → implement → test → review → pr → deploy` (with `deploy` optional/configurable per repo/env, e.g. `am deploy --env dev` + health probe check).
- **Real PR creation:** `GhPrOpener` (`gh pr create` using `GIT_TOKEN`; never `gh pr merge`) sets `pr_url` on `WorkItem`, marks `pr` as `passed`, and emits a `pr_raised` notification (webhook / Zoho Cliq / event stream).
- **Post-deploy verification:** `deploy` validator checks deploy exit code (`0`) and `/health` `200 OK` on the target environment, then notifies users of the live deployment.

## 5. Failed `main` / `develop` PR & CI Auto-Queue (`P0` / `P1`)
- **Target:** `features/webhooks/api.py`, `adapters/intake/service.py`, `adapters/queue/`.
- **Webhook triggers:** GitHub `check_suite` / `workflow_run` / `pull_request` failure events targeting `main`/`master` or `develop`.
- **Priority mapping:**
  - `main` / `master` failure → **`P0`** (`priority=100`)
  - `develop` failure → **`P1`** (`priority=50`)
  - Standard feature work → **`P2`** (`priority=0`)
- **Behavior:** Intake creates/retriggers a `WorkItem` (`autonomy="autonomous"`, idempotency key on `(repo, branch, sha)`) and admits it to `SpawnQueue`, where `P0`/`P1` automatically preempt normal feature jobs.
