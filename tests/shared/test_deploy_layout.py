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


def test_gateway_dockerfile_has_no_default_base() -> None:
    lines = (ROOT / "deploy/llm-gateway.Dockerfile").read_text(encoding="utf-8").splitlines()
    arg = next(line for line in lines if line.startswith("ARG BASE"))
    # worker:latest has no CLIs, so any default silently gives a gateway that answers nothing.
    assert arg.strip() == "ARG BASE"


def test_ci_builds_the_gateway_on_the_worker_image_and_checks_the_clis() -> None:
    text = (ROOT / ".github/workflows/am-dev-agent.yml").read_text(encoding="utf-8")
    assert "-f deploy/worker/Dockerfile -t gateway-base" in text
    assert "--build-arg BASE=gateway-base" in text
    assert "command -v cursor-agent && command -v agy" in text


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


def test_ci_stops_when_the_changed_file_diff_fails_and_probes_the_amctl_token() -> None:
    text = (ROOT / ".github/workflows/am-dev-agent.yml").read_text(encoding="utf-8")
    # a failed diff must not turn into "no image changed" (green run, nothing built)
    assert 'if ! files=$(git diff --name-only "$base" "$GITHUB_SHA")' in text
    assert "exit 1" in text.split("if ! files=")[1].split("fi")[0]
    # the login-image job checks read access to amctl, not just that the secret is set
    assert "gh api repos/AM-Portfolio/amctl --silent" in text


def test_session_jobs_start_with_am_and_do_not_repeat_code() -> None:
    from types import SimpleNamespace

    from am_dev_agent.adapters.dispatch.job_manifest import job_name, session_job_name

    def named(backend: str, sid: str, resumes: int = 0) -> str:
        return session_job_name(SimpleNamespace(id=sid, backend=backend, resume_count=resumes))

    assert named("cursor", "code-f801dca0195f") == "am-dev-agent-cursor-f801dca0195f"
    assert named("claude-code", "code-6549b6405348") == "am-dev-agent-claude-code-6549b6405348"
    assert named("codex", "code-8f3159dace1d", 2) == "am-dev-agent-codex-8f3159dace1d-r2"
    assert job_name("am-dev-agent-mirror", "am-x") == "am-dev-agent-mirror-am-x"
