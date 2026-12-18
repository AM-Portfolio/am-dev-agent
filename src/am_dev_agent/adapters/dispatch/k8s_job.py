"""Launch sessions, mirror refreshes and ops as Kubernetes Jobs (extra `k8s`).

The kubernetes client is imported only when a Job is actually created, so the API and
the tests run without it. A Job that already exists (HTTP 409) counts as launched:
several API replicas run the dispatch loop and may race on the same name.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from am_dev_agent.adapters.dispatch.job_manifest import (
    job_name,
    mirror_job_manifest,
    op_job_manifest,
    session_job_manifest,
)
from am_dev_agent.shared.logging_setup import get_logger

if TYPE_CHECKING:
    from am_dev_agent.adapters.coding.base import CodingSession

__all__ = [
    "JobLaunchError",
    "K8sJobDispatcher",
    "job_name",
    "mirror_job_manifest",
    "op_job_manifest",
    "session_job_manifest",
]

log = get_logger("dispatch.k8s")

CreateJob = Callable[[str, dict[str, Any]], Any]  # (namespace, manifest)


class JobLaunchError(RuntimeError):
    """Job creation failed. Carries only status and reason: an ApiException body can
    echo the submitted manifest or server details, so it is never logged or chained."""

    def __init__(self, name: str, status: Any, reason: Any) -> None:
        super().__init__(f"job create failed name={name} status={status} reason={reason}")
        self.status = status
        self.reason = reason


def _kubernetes_create_job() -> CreateJob:
    from kubernetes import client, config  # lazy: extra `k8s`

    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    api = client.BatchV1Api()

    def create(namespace: str, body: dict[str, Any]) -> Any:
        return api.create_namespaced_job(namespace=namespace, body=body)

    return create


class K8sJobDispatcher:
    def __init__(self, *, create_job: CreateJob | None = None) -> None:
        self._create_job = create_job

    def launch(self, session: CodingSession) -> None:
        self._submit(session_job_manifest(session))

    def launch_mirror(self, repo: str) -> None:
        self._submit(mirror_job_manifest(repo))

    def launch_op(self, op: str, session_id: str, attempt: int = 0) -> None:
        self._submit(op_job_manifest(op, session_id, attempt))

    def _submit(self, manifest: dict[str, Any]) -> None:
        if self._create_job is None:
            self._create_job = _kubernetes_create_job()
        meta = manifest["metadata"]
        try:
            self._create_job(meta["namespace"], manifest)
        except Exception as exc:
            status = getattr(exc, "status", None)
            if status == 409:
                log.info("job already exists name=%s; treating as launched", meta["name"])
                return
            reason = getattr(exc, "reason", None) or type(exc).__name__
            log.error("job create failed name=%s status=%s reason=%s", meta["name"], status, reason)
            raise JobLaunchError(meta["name"], status, reason) from None
        log.info("job created name=%s namespace=%s", meta["name"], meta["namespace"])
