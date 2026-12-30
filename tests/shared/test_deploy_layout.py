"""The per-piece Dockerfile copies must not drift from the originals they were copied from."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HEADER_LINES = 2  # "# Copy of ..." and "# Build: ..."


def _body(path: Path, skip: int = 0) -> str:
    return "\n".join(path.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")[skip:])


def test_worker_dockerfile_copy_matches_original() -> None:
    assert _body(ROOT / "deploy/worker/Dockerfile", HEADER_LINES) == _body(ROOT / "Dockerfile.worker")


def test_cli_login_dockerfile_copy_matches_original() -> None:
    copy = _body(ROOT / "deploy/cli-login/Dockerfile", HEADER_LINES)
    assert copy == _body(ROOT / "deploy/cli-setup.Dockerfile")


def test_gateway_dockerfile_has_a_default_base() -> None:
    lines = (ROOT / "deploy/llm-gateway.Dockerfile").read_text(encoding="utf-8").splitlines()
    arg = next(line for line in lines if line.startswith("ARG BASE"))
    assert arg.startswith("ARG BASE=") and len(arg) > len("ARG BASE=")  # CI cannot pass --build-arg


def test_dev_login_pods_use_the_one_shared_volume() -> None:
    """Live dev has one login volume. A per-CLI claim here would move a pod onto an empty volume."""
    import yaml

    docs = [d for d in yaml.safe_load_all((ROOT / "deploy/dev-cli-worker.yaml").read_text(encoding="utf-8")) if d]
    claims = {
        vol["persistentVolumeClaim"]["claimName"]
        for d in docs
        if d["kind"] == "Deployment"
        for vol in d["spec"]["template"]["spec"]["volumes"]
        if "persistentVolumeClaim" in vol
    }
    declared = {d["metadata"]["name"] for d in docs if d["kind"] == "PersistentVolumeClaim"}
    assert claims == {"am-dev-agent-cli-home"} == declared
