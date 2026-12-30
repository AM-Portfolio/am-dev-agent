"""Pure builders for worker / mirror / op Job manifests (plain dicts, no kubernetes import).

Secrets never appear as literal values: they reach the pod through secretKeyRef on the
Secret named by DEV_AGENT_WORKER_SECRET. Only WORKER_ENV_ALLOWLIST names are copied, and
only when their value carries no credential.
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any

from am_dev_agent.adapters.coding.op_marker import OP_JOB_DEADLINE_SEC
from am_dev_agent.shared.config import (
    cli_home_per_cli,
    env,
    mirror_pvc,
    worker_image,
    worker_namespace,
    worker_secret_name,
    worker_service_account,
)
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("dispatch.manifest")

WORKER_APP = "am-dev-agent-worker"
MIRROR_APP = "am-dev-agent-mirror"
WORKSPACE = "/workspace"
# Claude refuses --dangerously-skip-permissions as root; 1000 is "node" in the login pod too.
CLI_UID = 1000
CLI_HOME = "/home/node"
TTL_AFTER_FINISHED_SEC = 3600
# Delivered only via secretKeyRef: (env name, optional?)
SECRET_KEYS: tuple[tuple[str, bool], ...] = (
    ("DEV_AGENT_PG_URL", False),
    ("DEV_AGENT_REDIS_URL", True),
    ("DEV_AGENT_REDIS_USERNAME", True),
    ("DEV_AGENT_REDIS_PASSWORD", True),
    ("GIT_TOKEN", False),
    ("LANGFUSE_PUBLIC_KEY", True),
    ("LANGFUSE_SECRET_KEY", True),
)
# The only config copied as literal values: non-secret settings the worker reads. A new
# setting is NOT copied until it is added here (secrets go in SECRET_KEYS instead).
WORKER_ENV_ALLOWLIST: frozenset[str] = frozenset({
    # state backends and execution
    "DEV_AGENT_EXECUTION", "DEV_AGENT_SESSION_STORE", "DEV_AGENT_EVENT_LOG",
    "DEV_AGENT_QUEUE", "DEV_AGENT_LEASE", "DEV_AGENT_LEASE_TTL_SEC",
    "DEV_AGENT_AUTOSAVE_SEC", "DEV_AGENT_WORKER_STOP_GRACE_SEC",
    # lease owner of the run; session Jobs always set it from the session (never copied)
    "DEV_AGENT_WORKER_ID",
    "DEV_AGENT_REDIS_HOST", "DEV_AGENT_REDIS_PORT", "DEV_AGENT_REDIS_DB",
    "DEV_AGENT_REDIS_KEY_PREFIX",
    "DEV_AGENT_PG_CONNECT_TIMEOUT_SEC", "DEV_AGENT_PG_STATEMENT_TIMEOUT_MS",
    # caps
    "DEV_AGENT_GLOBAL_PARALLEL_MAX", "DEV_AGENT_REPO_PARALLEL_MAX", "DEV_AGENT_QUEUE_MAX",
    "DEV_AGENT_DISK_WATERMARK_MB", "DEV_AGENT_MIN_FREE_GB",
    # repo source and git
    "DEV_AGENT_REPO_SOURCE", "DEV_AGENT_MIRROR_ROOT", "DEV_AGENT_MIRROR_MAX_AGE_SEC",
    "DEV_AGENT_PROD_BRANCHES", "DEV_AGENT_GIT_BASE_URL", "DEV_AGENT_BASE_BRANCH",
    "DEV_AGENT_WORKTREE_ENABLED",
    # coding backends
    "DEV_AGENT_CODING_DRY_RUN", "DEV_AGENT_ENABLED_BACKENDS",
    "DEV_AGENT_CLAUDE_BIN", "DEV_AGENT_CLAUDE_SKIP_PERMISSIONS", "DEV_AGENT_CLAUDE_STREAM_JSON",
    "DEV_AGENT_SKILL_GATE", "DEV_AGENT_SKILL_UNPROVEN_PHASES",
    "LANGFUSE_HOST",
    "DEV_AGENT_CODEX_BIN", "DEV_AGENT_ANTIGRAVITY_BIN", "DEV_AGENT_ANTIGRAVITY_SKIP_PERMISSIONS",
    "DEV_AGENT_CODEX_SKIP_PERMISSIONS", "DEV_AGENT_CURSOR_BIN", "DEV_AGENT_CURSOR_SKIP_PERMISSIONS",
    "DEV_AGENT_OPENHANDS_LOCAL", "DEV_AGENT_OPENHANDS_URL",
    "DEV_AGENT_HERMES_LOCAL", "DEV_AGENT_HERMES_URL",
    # session policy, context and catalog
    "DEV_AGENT_AUTONOMY", "DEV_AGENT_ASK_TIMEOUT_SEC", "DEV_AGENT_CONTEXT_SEED",
    "DEV_AGENT_CACHE_DIR", "DEV_AGENT_CACHE_TTL_SEC", "DEV_AGENT_SKILLS_ROOT",
    "DEV_AGENT_CHAT_MEMORY_SEED", "DEV_AGENT_CHAT_MEMORY_MAX_TOKENS",
    "DEV_AGENT_MCP_HUB_ENABLED", "DEV_AGENT_MCP_HUB_SSE",
    # temporal and logging
    "DEV_AGENT_TEMPORAL_ENABLED", "DEV_AGENT_TEMPORAL_TARGET", "DEV_AGENT_TEMPORAL_NAMESPACE",
    "DEV_AGENT_TEMPORAL_TASK_QUEUE", "DEV_AGENT_TEMPORAL_CONNECT_TIMEOUT_SEC",
    "DEV_AGENT_LOG_LEVEL", "DEV_AGENT_FILE_LOG",
})
# Defense in depth on allowlisted values: URL userinfo, credential query keys, known
# token shapes (GitHub, GitLab, Slack, AWS, JWT, OpenAI/Stripe-style keys).
_SECRET_VALUE = re.compile(
    r"://[^/\s?#]*@"
    r"|(?i:[?&;](?:access_?token|api_?key|apikey|auth|key|password|passwd|pwd|secret"
    r"|sig|signature|token|x-amz-[a-z-]+)=)"
    r"|ghp_|gho_|ghs_|ghu_|ghr_|github_pat_|glpat-|xox[abposr]-|AKIA[0-9A-Z]{8}"
    r"|eyJ[A-Za-z0-9_-]{8,}|sk_live_|rk_live_|sk-[A-Za-z0-9]"
)
_MAX_NAME = 63


def job_name(prefix: str, *parts: str) -> str:
    """DNS-1123 label: lowercase alnum and '-', <= 63 chars; hashed when altered or cut."""
    raw = "-".join([prefix, *parts])
    clean = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9-]+", "-", raw.lower())).strip("-")
    if clean != raw or len(clean) > _MAX_NAME:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]
        clean = f"{clean[: _MAX_NAME - 9].rstrip('-')}-{digest}"
    return clean


def label_value(value: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", value)[:_MAX_NAME]
    return re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", clean)


def worker_env() -> list[dict[str, Any]]:
    """Allowlisted, credential-free config from this process, then the secret refs."""
    out: list[dict[str, Any]] = []
    for name in sorted(WORKER_ENV_ALLOWLIST):
        value = os.environ.get(name)
        if value is None:
            continue
        # A key namespace such as "sk-dev:" is not a key, and the API and worker must share it.
        if name != "DEV_AGENT_REDIS_KEY_PREFIX" and _SECRET_VALUE.search(value):
            log.warning("worker env %s looks like it holds a credential; not copied", name)
            continue
        out.append({"name": name, "value": value})
    out.append({"name": "DEV_AGENT_WORKSPACE_ROOT", "value": WORKSPACE})
    secret = worker_secret_name()
    for name, optional in SECRET_KEYS:
        ref = {"name": secret, "key": name, "optional": optional}
        out.append({"name": name, "valueFrom": {"secretKeyRef": ref}})
    return out


def _job(name: str, labels: dict[str, str], command: list[str], *, mirror_rw: bool) -> dict[str, Any]:
    labels = {k: label_value(v) for k, v in labels.items()}
    volumes: list[dict[str, Any]] = [{"name": "workspace", "emptyDir": {}}]
    mounts: list[dict[str, Any]] = [{"name": "workspace", "mountPath": WORKSPACE}]
    if mirror_pvc():
        volumes.append({"name": "mirror", "persistentVolumeClaim": {"claimName": mirror_pvc()}})
        mounts.append({
            "name": "mirror",
            "mountPath": env("DEV_AGENT_MIRROR_ROOT", "/mirror") or "/mirror",
            "readOnly": not mirror_rw,
        })
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": worker_namespace(), "labels": labels},
        "spec": {
            "backoffLimit": 0,
            "ttlSecondsAfterFinished": TTL_AFTER_FINISHED_SEC,
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "restartPolicy": "Never",
                    "serviceAccountName": worker_service_account(),
                    # workers never call the Kubernetes API: no token in the pod
                    "automountServiceAccountToken": False,
                    "containers": [{
                        "name": "worker",
                        "image": worker_image(),
                        "command": command,
                        "env": worker_env(),
                        "volumeMounts": mounts,
                    }],
                    "volumes": volumes,
                },
            },
        },
    }


def _run_as_cli_user(manifest: dict[str, Any]) -> None:
    """Session and op Jobs run unprivileged. The mirror Job writes the shared volume, so not it."""
    manifest["spec"]["template"]["spec"]["securityContext"] = {
        "runAsUser": CLI_UID, "runAsGroup": CLI_UID, "fsGroup": CLI_UID, "runAsNonRoot": True,
    }


def _mount_cli_home(manifest: dict[str, Any], backend: str) -> None:
    """The volume holding the CLI logins (deploy/dev-cli-worker.yaml), when configured.

    One shared volume by default, as in live dev. With DEV_AGENT_CLI_HOME_PER_CLI each CLI
    gets its own (<name>-<cli>), so a run cannot read another CLI's login; Claude keeps the
    configured name, where its login already is.
    """
    claim = env("DEV_AGENT_CLI_HOME_PVC")
    if not claim:
        return
    if cli_home_per_cli() and backend != "claude-code":
        claim = f"{claim}-{backend}"
    spec = manifest["spec"]["template"]["spec"]
    spec["volumes"].append({"name": "cli-home", "persistentVolumeClaim": {"claimName": claim}})
    container = spec["containers"][0]
    container["volumeMounts"].append({"name": "cli-home", "mountPath": CLI_HOME})
    container["env"].append({"name": "HOME", "value": CLI_HOME})
    # Never give an unattended session the login owner's claude.ai connectors (mail, drive, ...).
    container["env"].append({"name": "ENABLE_CLAUDEAI_MCP_SERVERS", "value": "false"})


def session_job_name(session: Any) -> str:
    """One name per run: a resume gets its own, so a finished Job cannot block it.

    Starts with the CLI that runs it (am-dev-agent-claude-code-...), so pods are told apart; the "am-"
    prefix matches the login pods (am-dev-agent-cli-worker-*). The session id's own "code-" is left out of
    the name, or a Claude run would read "claude-code-code-...".

    Also the run's lease owner (DEV_AGENT_WORKER_ID): a worker of an earlier run of the
    same session cannot renew or release the lease of this one.
    """
    sid = session.id.removeprefix("code-")
    parts = [sid] if not session.resume_count else [sid, f"r{session.resume_count}"]
    return job_name("am-dev-agent", session.backend, *parts)


def session_job_manifest(session: Any) -> dict[str, Any]:
    sid = session.id
    name = session_job_name(session)
    manifest = _job(
        name,
        {"app": WORKER_APP, "session": sid, "backend": session.backend},
        ["python", "-m", "am_dev_agent.worker.run_session", sid],
        mirror_rw=False,
    )
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    _run_as_cli_user(manifest)
    _mount_cli_home(manifest, session.backend)
    owner = getattr(session, "worker_id", None) or name
    container["env"] = [e for e in container["env"] if e["name"] != "DEV_AGENT_WORKER_ID"]
    container["env"].append({"name": "DEV_AGENT_WORKER_ID", "value": owner})
    return manifest


def op_job_manifest(op: str, session_id: str, attempt: int = 0) -> dict[str, Any]:
    """One Job per op attempt: a later attempt within the TTL must not hit the old name.

    The attempt is the session's op_seq; run_op does nothing unless it still matches.
    """
    seq = max(0, int(attempt))
    manifest = _job(
        job_name("am-dev-agent-op", op, session_id, f"a{seq}"),
        {"app": WORKER_APP, "session": session_id, "op": op},
        ["python", "-m", "am_dev_agent.worker.run_op", op, session_id, "--seq", str(seq)],
        mirror_rw=False,
    )
    _run_as_cli_user(manifest)
    # Killed before its marker goes stale (OP_STALE_SEC): a taken-over op is never still running.
    manifest["spec"]["activeDeadlineSeconds"] = OP_JOB_DEADLINE_SEC
    return manifest


def mirror_job_manifest(repo: str) -> dict[str, Any]:
    return _job(
        job_name("am-dev-agent-mirror", repo),
        {"app": MIRROR_APP, "repo": repo},
        ["python", "-m", "am_dev_agent.mirror", "--repo", repo],
        mirror_rw=True,
    )
