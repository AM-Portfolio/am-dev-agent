"""Pure builders for worker / mirror / op Job manifests (plain dicts, no kubernetes import).

Secrets never appear as literal values: they reach the pod through secretKeyRef on the
Secret named by DEV_AGENT_WORKER_SECRET. Only non-secret DEV_AGENT_* config is copied.
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any

from am_dev_agent.shared.config import (
    env,
    mirror_pvc,
    worker_image,
    worker_namespace,
    worker_secret_name,
    worker_service_account,
)

WORKER_APP = "am-dev-agent-worker"
MIRROR_APP = "am-dev-agent-mirror"
WORKSPACE = "/workspace"
TTL_AFTER_FINISHED_SEC = 3600
# Delivered only via secretKeyRef: (env name, optional?)
SECRET_KEYS: tuple[tuple[str, bool], ...] = (
    ("DEV_AGENT_PG_URL", False),
    ("DEV_AGENT_REDIS_PASSWORD", True),
    ("GIT_TOKEN", False),
)
_SECRET_NAME = re.compile(r"(?i)(SECRET|TOKEN|PASSW|CREDENTIAL|PRIVATE|API_?KEY|_KEY$|AUTH)")
_SECRET_VALUE = re.compile(r"(://[^/\s@]*:[^/\s@]*@|ghp_|gho_|ghs_|github_pat_|sk-[A-Za-z0-9])")
# API-only settings the worker must not inherit, or that the manifest sets itself.
_NOT_COPIED = frozenset({
    "DEV_AGENT_HOST", "DEV_AGENT_PORT", "DEV_AGENT_CORS_ORIGINS", "DEV_AGENT_WORKSPACE_ROOT",
})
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
    """Non-secret DEV_AGENT_* config from this process, then the secret refs."""
    secret_names = {name for name, _ in SECRET_KEYS}
    out: list[dict[str, Any]] = []
    for name in sorted(os.environ):
        value = os.environ[name]
        if (
            not name.startswith("DEV_AGENT_")
            or name.startswith("DEV_AGENT_WORKER_")
            or name in secret_names
            or name in _NOT_COPIED
            or _SECRET_NAME.search(name)
            or _SECRET_VALUE.search(value)
        ):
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


def session_job_manifest(session: Any) -> dict[str, Any]:
    """One Job per run; a resume gets its own name so a finished Job cannot block it."""
    sid = session.id
    parts = [sid] if not session.resume_count else [sid, f"r{session.resume_count}"]
    return _job(
        job_name("dev-agent", *parts),
        {"app": WORKER_APP, "session": sid},
        ["python", "-m", "am_dev_agent.worker.run_session", sid],
        mirror_rw=False,
    )


def op_job_manifest(op: str, session_id: str) -> dict[str, Any]:
    return _job(
        job_name("dev-agent-op", op, session_id),
        {"app": WORKER_APP, "session": session_id, "op": op},
        ["python", "-m", "am_dev_agent.worker.run_session", session_id, "--op", op],
        mirror_rw=False,
    )


def mirror_job_manifest(repo: str) -> dict[str, Any]:
    return _job(
        job_name("dev-agent-mirror", repo),
        {"app": MIRROR_APP, "repo": repo},
        ["python", "-m", "am_dev_agent.mirror", "--repo", repo],
        mirror_rw=True,
    )
