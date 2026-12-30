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
    assert arg.startswith("ARG BASE=") and len(arg) > len("ARG BASE=")
    # The default must be an image CI can pull: laptop-only "local-*" tags are not in ghcr.
    assert "/am-dev-agent-worker:" in arg and ":local-" not in arg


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


def test_changed_images_only_rebuilds_what_a_path_touches() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("ci_changed_images", ROOT / "scripts/ci_changed_images.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    changed = mod.changed_images

    assert changed(["deploy/gateway/helm/values.dev.yaml"]) == {"api": False, "worker": False, "gateway": False}
    assert changed([".github/workflows/am-dev-agent.yml"]) == {"api": False, "worker": False, "gateway": False}
    assert changed(["deploy/llm-gateway.Dockerfile"]) == {"api": False, "worker": False, "gateway": True}
    assert changed(["deploy/worker/README.md"]) == {"api": False, "worker": True, "gateway": False}
    assert changed(["Dockerfile.worker"]) == {"api": False, "worker": True, "gateway": False}
    assert changed(["helm/values.yaml"]) == {"api": True, "worker": False, "gateway": False}
    assert changed(["src\\am_dev_agent\\app.py"]) == {"api": True, "worker": True, "gateway": True}
    assert changed([]) == {"api": False, "worker": False, "gateway": False}
