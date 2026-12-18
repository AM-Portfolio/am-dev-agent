"""Launch sessions, mirror refreshes and ops as Kubernetes Jobs (extra `k8s`).

The kubernetes client is imported only when a Job is actually created, so the API and
the tests run without it. A Job that already exists (HTTP 409) and is still active
counts as launched: several API replicas run the dispatch loop and may race on the same
name. A *finished* one (it keeps its name for ttlSecondsAfterFinished) is deleted and a
retryable JobLaunchError is raised: the dispatch loop requeues without counting a
failed attempt, and the next pass creates a fresh Job under the same name. Every path
that sends a session back to `queued` without a resume relaunches the same name.

Known gap: a worker that requeues itself while its pod is still exiting leaves an
*active* Job, so the relaunch counts as launched and nothing new starts; it recovers
when the running queue slot expires (TTL) and the reaper re-admits the stuck session.
launch_op callers ignore `retryable`: each op attempt gets a fresh op_seq Job name.
The API needs get/create/delete on batch jobs (not on jobs/status).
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
ReadJob = Callable[[str, str], Any]  # (namespace, name) -> V1Job or dict
DeleteJob = Callable[[str, str], Any]  # (namespace, name); background propagation


class JobLaunchError(RuntimeError):
    """Job creation failed. Carries only status and reason: an ApiException body can
    echo the submitted manifest or server details, so it is never logged or chained.

    retryable: launch again next pass without counting a failed attempt (a finished
    Job under the same name was removed, or removing it failed)."""

    def __init__(self, name: str, status: Any, reason: Any, *, retryable: bool = False) -> None:
        super().__init__(f"job create failed name={name} status={status} reason={reason}")
        self.status = status
        self.reason = reason
        self.retryable = retryable


def _kubernetes_api() -> tuple[CreateJob, ReadJob, DeleteJob]:
    from kubernetes import client, config  # lazy: extra `k8s`

    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    api = client.BatchV1Api()

    def create(namespace: str, body: dict[str, Any]) -> Any:
        return api.create_namespaced_job(namespace=namespace, body=body)

    def read(namespace: str, name: str) -> Any:
        # the Job itself carries .status; the jobs/status subresource would need its own
        # `get` permission, which the API's Role does not grant
        return api.read_namespaced_job(name=name, namespace=namespace)

    def delete(namespace: str, name: str) -> Any:
        return api.delete_namespaced_job(
            name=name, namespace=namespace, propagation_policy="Background"
        )

    return create, read, delete


def _field(obj: Any, *names: str) -> Any:
    """First present attribute/key among names (V1Job objects and plain dicts)."""
    for name in names:
        value = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
        if value is not None:
            return value
    return None


def job_finished(job: Any) -> bool:
    """Succeeded or failed for good: a Complete/Failed condition, a completion time, or
    succeeded/failed pods with none active (backoffLimit is 0)."""
    status = _field(job, "status") or {}
    for cond in _field(status, "conditions") or []:
        if _field(cond, "type") in ("Complete", "Failed") and str(_field(cond, "status")) == "True":
            return True
    if _field(status, "completion_time", "completionTime"):
        return True
    done = (_field(status, "succeeded") or 0) + (_field(status, "failed") or 0)
    return bool(done) and not (_field(status, "active") or 0)


class K8sJobDispatcher:
    def __init__(
        self,
        *,
        create_job: CreateJob | None = None,
        read_job: ReadJob | None = None,
        delete_job: DeleteJob | None = None,
    ) -> None:
        self._create_job = create_job
        self._read_job = read_job
        self._delete_job = delete_job

    def launch(self, session: CodingSession) -> None:
        self._submit(session_job_manifest(session))

    def launch_mirror(self, repo: str) -> None:
        self._submit(mirror_job_manifest(repo))

    def launch_op(self, op: str, session_id: str, attempt: int = 0) -> None:
        self._submit(op_job_manifest(op, session_id, attempt))

    def _api(self) -> None:
        if self._create_job is None or self._read_job is None or self._delete_job is None:
            create, read, delete = _kubernetes_api()
            self._create_job = self._create_job or create
            self._read_job = self._read_job or read
            self._delete_job = self._delete_job or delete

    def _submit(self, manifest: dict[str, Any]) -> None:
        if self._create_job is None:
            self._api()
        meta = manifest["metadata"]
        name, namespace = meta["name"], meta["namespace"]
        try:
            self._create_job(namespace, manifest)
        except Exception as exc:
            status = getattr(exc, "status", None)
            if status == 409:
                self._existing(namespace, name)
                return
            reason = getattr(exc, "reason", None) or type(exc).__name__
            log.error("job create failed name=%s status=%s reason=%s", name, status, reason)
            raise JobLaunchError(name, status, reason) from None
        log.info("job created name=%s namespace=%s", name, namespace)

    def _existing(self, namespace: str, name: str) -> None:
        """409: an active Job counts as launched; a finished one is removed, then retry."""
        if self._read_job is None or self._delete_job is None:
            self._api()
        try:
            job = self._read_job(namespace, name)
        except Exception as exc:
            status = getattr(exc, "status", None)
            reason = getattr(exc, "reason", None) or type(exc).__name__
            log.error("existing job read failed name=%s status=%s reason=%s", name, status, reason)
            raise JobLaunchError(name, status, reason) from None
        if not job_finished(job):
            log.info("job already exists and is active name=%s; treating as launched", name)
            return
        try:
            self._delete_job(namespace, name)
        except Exception as exc:
            status = getattr(exc, "status", None)
            reason = getattr(exc, "reason", None) or type(exc).__name__
            log.warning("finished job delete failed name=%s status=%s reason=%s", name, status, reason)
            raise JobLaunchError(name, status, f"finished job not deleted: {reason}", retryable=True) from None
        log.info("finished job deleted name=%s; relaunching next pass", name)
        raise JobLaunchError(name, 409, "finished job deleted; relaunch", retryable=True)
