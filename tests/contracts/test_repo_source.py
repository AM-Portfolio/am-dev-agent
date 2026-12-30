"""Contract tests for RepoSourcePort: the VPS mirror and the plain clone fallback.

All remotes are local bare repos reached over file:// (no network).
"""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

import pytest

from am_dev_agent.adapters.repo_source.clone import CloneRepoSource
from am_dev_agent.adapters.repo_source.mirror import MirrorRepoSource
from am_dev_agent.adapters.repo_source.port import PreparedRepo, RepoSourcePort
from am_dev_agent.shared.errors import BadRequestError

TOKEN = "ghp_SDDTESTTOKEN_never_in_config_0123456789"


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-c", "core.hooksPath=", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


class Upstream:
    """A bare remote under <base>/<name>.git plus a work clone that pushes to it."""

    def __init__(self, base: Path, name: str, branch: str = "main") -> None:
        self.bare = base / f"{name}.git"
        self.work = base.parent / f"work-{name}"
        _git(base, "init", "--bare", "-b", branch, str(self.bare))
        self.work.mkdir(parents=True)
        _git(self.work, "init", "-b", branch)
        _git(self.work, "config", "user.email", "t@example.com")
        _git(self.work, "config", "user.name", "t")
        _git(self.work, "remote", "add", "origin", str(self.bare))
        self.commit("init", branch=branch)

    def commit(self, msg: str, *, branch: str = "main", files: dict[str, bytes] | None = None) -> str:
        _git(self.work, "checkout", "-q", "-B", branch)
        for name, data in (files or {f"{msg}.txt": msg.encode()}).items():
            (self.work / name).write_bytes(data)
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", msg)
        _git(self.work, "push", "-q", "-f", "origin", f"{branch}:{branch}")
        return _git(self.work, "rev-parse", "HEAD")


@pytest.fixture
def remotes(tmp_path: Path) -> Path:
    base = tmp_path / "remotes"
    base.mkdir()
    return base


@pytest.fixture(params=["mirror", "clone"])
def source_factory(request, tmp_path: Path, remotes: Path):
    def make() -> RepoSourcePort:
        base_url = remotes.as_uri()
        if request.param == "mirror":
            return MirrorRepoSource(
                root=tmp_path / "mirrors",
                base_url=base_url,
                prod_branches=["main", "master"],
                max_age_sec=300,
            )
        return CloneRepoSource(base_url=base_url, prod_branches=["main", "master"])

    make.kind = request.param  # type: ignore[attr-defined]
    return make


def test_prepare_checks_out_production_branch_and_sha(source_factory, remotes, tmp_path):
    up = Upstream(remotes, "demo")
    head = up.commit("second")
    src = source_factory()
    src.refresh("demo")
    assert src.has("demo")
    prepared = src.prepare("demo", dest=tmp_path / "dest")
    assert isinstance(prepared, PreparedRepo)
    assert prepared.base_branch == "main"
    assert prepared.base_sha == head
    assert _git(prepared.repo_root, "rev-parse", "HEAD") == head
    assert _git(prepared.repo_root, "branch", "--show-current") == "main"
    # origin is the real remote, so pushes go there
    assert _git(prepared.repo_root, "remote", "get-url", "origin").endswith("/demo.git")


def test_master_is_used_when_main_is_absent(source_factory, remotes, tmp_path):
    up = Upstream(remotes, "core", branch="master")
    # a decoy feature branch is the remote HEAD; it must not be chosen
    up.commit("feature work", branch="feature/x")
    _git(up.bare, "symbolic-ref", "HEAD", "refs/heads/feature/x")
    master_sha = _git(up.bare, "rev-parse", "refs/heads/master")
    src = source_factory()
    assert src.refresh("core") == master_sha
    prepared = src.prepare("core", dest=tmp_path / "dest")
    assert prepared.base_branch == "master"
    assert prepared.base_sha == master_sha
    assert _git(prepared.repo_root, "branch", "--show-current") == "master"


def test_no_production_branch_raises(source_factory, remotes, tmp_path):
    Upstream(remotes, "odd", branch="develop")
    src = source_factory()
    with pytest.raises(BadRequestError, match="no production branch"):
        src.refresh("odd")
    with pytest.raises(BadRequestError, match="no production branch"):
        src.prepare("odd", dest=tmp_path / "dest")


def test_prepare_resume_branch_checks_out_pushed_branch(source_factory, remotes, tmp_path):
    up = Upstream(remotes, "demo")
    main_sha = _git(up.bare, "rev-parse", "refs/heads/main")
    feat_sha = up.commit("agent work", branch="feature/login")
    src = source_factory()
    src.refresh("demo")
    prepared = src.prepare("demo", dest=tmp_path / "dest", branch="feature/login")
    assert prepared.base_branch == "main"
    assert prepared.base_sha == main_sha
    # repo_root stays on the production branch; the pushed branch is a local ref
    # (not checked out) so GitWorktreeManager can attach a worktree to it.
    assert _git(prepared.repo_root, "branch", "--show-current") == "main"
    assert _git(prepared.repo_root, "rev-parse", "HEAD") == main_sha
    assert _git(prepared.repo_root, "rev-parse", "refs/heads/feature/login") == feat_sha
    assert (
        _git(prepared.repo_root, "rev-parse", "--abbrev-ref", "feature/login@{upstream}")
        == "origin/feature/login"
    )


def test_resume_then_worktree_manager_attaches_pushed_branch(source_factory, remotes, tmp_path):
    from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager

    up = Upstream(remotes, "demo")
    up.commit("agent work 1", branch="feature/add-login")
    feat_sha = up.commit("agent work 2", branch="feature/add-login")
    src = source_factory()
    src.refresh("demo")
    prepared = src.prepare("demo", dest=tmp_path / "prepared" / "demo", branch="feature/add-login")
    mgr = GitWorktreeManager(root=tmp_path / "ws", enabled=True, base_branch="develop")
    info = mgr.create(
        repo="demo",
        session_id="code-2",
        task="add login",
        repo_root=prepared.repo_root,
        base_branch=prepared.base_branch,
    )
    assert info.branch == "feature/add-login"
    wt = Path(info.worktree_path)
    assert _git(wt, "branch", "--show-current") == "feature/add-login"
    assert _git(wt, "rev-parse", "HEAD") == feat_sha
    assert (wt / "agent work 2.txt").is_file()
    assert info.base_sha == prepared.base_sha


@pytest.mark.parametrize("bad", ["../x", "a/b", "..", "-x", "C:\\abs", "/abs"])
def test_worktree_manager_validates_repo_with_prepared_root(remotes, tmp_path, bad):
    from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager

    Upstream(remotes, "demo")
    src = CloneRepoSource(base_url=remotes.as_uri(), prod_branches=["main"])
    prepared = src.prepare("demo", dest=tmp_path / "prepared" / "demo")
    mgr = GitWorktreeManager(root=tmp_path / "ws", enabled=True, base_branch="develop")
    with pytest.raises(BadRequestError):
        mgr.create(
            repo=bad,
            session_id="code-3",
            task="add login",
            repo_root=prepared.repo_root,
            base_branch=prepared.base_branch,
        )
    assert not (tmp_path / "x").exists()
    assert not any((tmp_path / "ws").glob("**/wt-*"))


def test_mirror_validates_branch_before_network(remotes, tmp_path, monkeypatch):
    Upstream(remotes, "demo")
    src = MirrorRepoSource(
        root=tmp_path / "mirrors", base_url=remotes.as_uri(), prod_branches=["main"], max_age_sec=300
    )
    src.refresh("demo")
    calls: list[list[str]] = []
    real = src.git.run

    def spy(args, **kw):
        calls.append(list(args))
        return real(args, **kw)

    monkeypatch.setattr(src.git, "run", spy)
    with pytest.raises(BadRequestError, match="invalid branch"):
        src.prepare("demo", dest=tmp_path / "dest", branch="--upload-pack=evil")
    assert not any(c and c[0] == "clone" for c in calls)


def test_failed_prepare_leaves_preexisting_empty_dest_empty(source_factory, remotes, tmp_path):
    Upstream(remotes, "demo")
    src = source_factory()
    src.refresh("demo")
    dest = tmp_path / "dest"
    dest.mkdir()
    with pytest.raises(BadRequestError):
        src.prepare("demo", dest=dest, branch="feature/missing")
    assert dest.is_dir() and not any(dest.iterdir())
    prepared = src.prepare("demo", dest=dest)
    assert prepared.base_branch == "main"


def test_refresh_picks_up_new_commit(source_factory, remotes, tmp_path):
    up = Upstream(remotes, "demo")
    src = source_factory()
    first = src.refresh("demo")
    newer = up.commit("upstream change")
    assert newer != first
    assert src.refresh("demo") == newer
    assert src.age_sec("demo") is not None and src.age_sec("demo") < 60
    prepared = src.prepare("demo", dest=tmp_path / "dest")
    assert prepared.base_sha == newer


def test_mirror_prepare_does_not_copy_objects(remotes, tmp_path):
    up = Upstream(remotes, "big")
    up.commit("blobs", files={f"blob{i}.bin": os.urandom(10 * 1024 * 1024) for i in range(5)})
    src = MirrorRepoSource(
        root=tmp_path / "mirrors", base_url=remotes.as_uri(), prod_branches=["main"], max_age_sec=300
    )
    src.refresh("big")
    mirror = tmp_path / "mirrors" / "big.git"
    assert _dir_size(mirror / "objects") > 50 * 1024 * 1024 * 0.95
    prepared = src.prepare("big", dest=tmp_path / "dest")
    alternates = prepared.repo_root / ".git" / "objects" / "info" / "alternates"
    lines = [ln.strip() for ln in alternates.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert [Path(ln).resolve() for ln in lines] == [(mirror / "objects").resolve()]
    assert _dir_size(prepared.repo_root / ".git" / "objects") < 5 * 1024 * 1024


def test_mirror_settings_keep_borrowed_objects(remotes, tmp_path):
    Upstream(remotes, "demo")
    src = MirrorRepoSource(
        root=tmp_path / "mirrors", base_url=remotes.as_uri(), prod_branches=["main"], max_age_sec=300
    )
    assert not src.has("demo") and src.age_sec("demo") is None
    src.refresh("demo")
    mirror = tmp_path / "mirrors" / "demo.git"
    assert _git(mirror, "config", "gc.auto") == "0"
    assert _git(mirror, "config", "gc.pruneExpire") == "never"
    assert _git(mirror, "for-each-ref", "--format=%(refname)", "refs/heads") == "refs/heads/main"


def test_token_never_written_to_git_config_or_logs(source_factory, remotes, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("GIT_TOKEN", TOKEN)
    caplog.set_level(logging.DEBUG)
    up = Upstream(remotes, "demo")
    up.commit("feature", branch="feature/a")
    src = source_factory()
    src.refresh("demo")
    prepared = src.prepare("demo", dest=tmp_path / "dest", branch="feature/a")
    with pytest.raises(BadRequestError) as err:
        src.prepare("demo", dest=tmp_path / "dest2", branch="feature/missing")
    assert TOKEN not in str(err.value)
    assert TOKEN not in caplog.text
    for cfg in [prepared.repo_root / ".git" / "config", *(tmp_path / "mirrors").glob("*.git/config")]:
        assert TOKEN not in cfg.read_text(encoding="utf-8")
    assert TOKEN not in _git(prepared.repo_root, "remote", "get-url", "origin")


def test_askpass_helper_answers_git_with_token(tmp_path, monkeypatch):
    """git itself runs the helper (no network): `git credential fill` prompts via GIT_ASKPASS."""
    from am_dev_agent.adapters.repo_source.gitcmd import GitRunner

    monkeypatch.setenv("GIT_TOKEN", TOKEN)
    runner = GitRunner()
    try:
        out = runner.run(
            ["credential", "fill"],
            cwd=tmp_path,
            network=True,
            input_text="protocol=https\nhost=example.invalid\n\n",
            log_output=False,
        )
        assert f"password={TOKEN}" in out.splitlines()
        assert "username=x-access-token" in out.splitlines()
        assert TOKEN not in runner.askpass_path().read_text(encoding="utf-8")
    finally:
        runner.close()


def test_redact_removes_token_from_text():
    from am_dev_agent.adapters.repo_source.gitcmd import _redact

    assert _redact(f"fatal: bad ref {TOKEN} here {TOKEN}", TOKEN) == "fatal: bad ref *** here ***"
    assert _redact("nothing secret", "") == "nothing secret"


def test_failing_git_command_does_not_leak_token(tmp_path, monkeypatch, caplog):
    from am_dev_agent.adapters.repo_source.gitcmd import GitRunner

    monkeypatch.setenv("GIT_TOKEN", TOKEN)
    caplog.set_level(logging.DEBUG)
    repo = tmp_path / "r"
    _git(tmp_path, "init", "-q", str(repo))
    runner = GitRunner()
    try:
        # git echoes the unknown revision (the token) back on stderr
        with pytest.raises(BadRequestError) as err:
            runner.run(["rev-parse", "--verify", f"{TOKEN}^{{commit}}"], cwd=repo, network=True)
    finally:
        runner.close()
    assert TOKEN not in str(err.value)
    assert TOKEN not in caplog.text
    assert "***" in str(err.value) or "***" in caplog.text


def _spy_refresh(monkeypatch) -> list[int]:
    calls: list[int] = []
    real = MirrorRepoSource._refresh_locked

    def counting(self, repo):
        calls.append(1)
        return real(self, repo)

    monkeypatch.setattr(MirrorRepoSource, "_refresh_locked", counting)
    return calls


def _mirror(tmp_path: Path, remotes: Path) -> MirrorRepoSource:
    return MirrorRepoSource(
        root=tmp_path / "mirrors", base_url=remotes.as_uri(), prod_branches=["main"], max_age_sec=300
    )


def _make_stale(tmp_path: Path, repo: str) -> None:
    (tmp_path / "mirrors" / f"{repo}.git" / "dev-agent-refreshed").write_text("0\n", encoding="utf-8")


def _threads(n: int, fn) -> list[BaseException]:
    import threading

    errors: list[BaseException] = []
    barrier = threading.Barrier(n)

    def run(i: int) -> None:
        try:
            barrier.wait()
            fn(i)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    ts = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return errors


@pytest.mark.parametrize("state", ["missing", "stale"])
def test_concurrent_prepare_threads_refresh_once(remotes, tmp_path, monkeypatch, state):
    up = Upstream(remotes, "demo")
    if state == "stale":
        _mirror(tmp_path, remotes).refresh("demo")
        _make_stale(tmp_path, "demo")
    head = up.commit("newer")
    calls = _spy_refresh(monkeypatch)
    results: dict[int, str] = {}

    def work(i: int) -> None:
        # separate instances, like separate workers in one process
        results[i] = _mirror(tmp_path, remotes).prepare("demo", dest=tmp_path / f"d{i}").base_sha

    errors = _threads(8, work)
    assert errors == []
    assert len(calls) == 1
    assert set(results.values()) == {head}


def test_concurrent_refresh_threads_all_succeed(remotes, tmp_path):
    up = Upstream(remotes, "demo")
    head = up.commit("x")
    out: list[str] = []
    errors = _threads(8, lambda i: out.append(_mirror(tmp_path, remotes).refresh("demo")))
    assert errors == []
    assert out == [head] * 8


_CHILD = r"""
import sys
from pathlib import Path
from am_dev_agent.adapters.repo_source.mirror import MirrorRepoSource
root, base, dest, count, mode = sys.argv[1:6]
real = MirrorRepoSource._refresh_locked
def counting(self, repo):
    with open(count, "a", encoding="utf-8") as fh:
        fh.write("1\n")
    return real(self, repo)
MirrorRepoSource._refresh_locked = counting
src = MirrorRepoSource(root=Path(root), base_url=base, prod_branches=["main"], max_age_sec=300)
if mode == "prepare":
    print(src.prepare("demo", dest=Path(dest)).base_sha)
else:
    print(src.refresh("demo"))
"""


@pytest.mark.parametrize("state", ["missing", "stale"])
@pytest.mark.parametrize("mode", ["prepare", "refresh"])
def test_concurrent_processes(remotes, tmp_path, state, mode):
    import sys

    up = Upstream(remotes, "demo")
    if state == "stale":
        _mirror(tmp_path, remotes).refresh("demo")
        _make_stale(tmp_path, "demo")
    head = up.commit("newer")
    count = tmp_path / "count.txt"
    env = dict(os.environ)
    src_dir = str(Path(__file__).resolve().parents[2] / "src")
    env["PYTHONPATH"] = src_dir + os.pathsep + env.get("PYTHONPATH", "")
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _CHILD, str(tmp_path / "mirrors"), remotes.as_uri(),
             str(tmp_path / f"p{i}"), str(count), mode],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for i in range(4)
    ]
    outs = [p.communicate(timeout=180) for p in procs]
    for p, (out, err) in zip(procs, outs):
        assert p.returncode == 0, err
        assert out.strip() == head
    refreshes = len(count.read_text(encoding="utf-8").splitlines())
    if mode == "prepare":
        assert refreshes == 1
    else:
        assert refreshes == 4


def test_prepare_uses_stale_mirror_when_refresh_fails(remotes, tmp_path, monkeypatch, caplog):
    up = Upstream(remotes, "demo")
    _mirror(tmp_path, remotes).refresh("demo")
    _make_stale(tmp_path, "demo")
    head = up.commit("newer")

    def boom(self, repo):
        raise BadRequestError("refresh exploded")

    monkeypatch.setattr(MirrorRepoSource, "_refresh_locked", boom)
    caplog.set_level(logging.WARNING)
    prepared = _mirror(tmp_path, remotes).prepare("demo", dest=tmp_path / "dest")
    assert prepared.base_sha == head  # the clone fetched the delta from origin
    assert "stale mirror" in caplog.text


def test_prepare_fails_when_mirror_missing_and_refresh_fails(remotes, tmp_path, monkeypatch):
    Upstream(remotes, "demo")

    def boom(self, repo):
        raise BadRequestError("refresh exploded")

    monkeypatch.setattr(MirrorRepoSource, "_refresh_locked", boom)
    with pytest.raises(BadRequestError, match="refresh exploded"):
        _mirror(tmp_path, remotes).prepare("demo", dest=tmp_path / "dest")


def test_prepare_uses_stale_mirror_when_lock_is_held(remotes, tmp_path, caplog):
    from am_dev_agent.adapters.repo_source.mirror import mirror_lock

    up = Upstream(remotes, "demo")
    _mirror(tmp_path, remotes).refresh("demo")
    _make_stale(tmp_path, "demo")
    head = up.commit("newer")
    src = MirrorRepoSource(
        root=tmp_path / "mirrors", base_url=remotes.as_uri(), prod_branches=["main"],
        max_age_sec=300, lock_wait_sec=0.3,
    )
    caplog.set_level(logging.WARNING)
    import threading

    held = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with mirror_lock(tmp_path / "mirrors" / "demo.git", timeout=5):
            held.set()
            release.wait(10)

    t = threading.Thread(target=holder)
    t.start()
    try:
        assert held.wait(5)
        prepared = src.prepare("demo", dest=tmp_path / "dest")
    finally:
        release.set()
        t.join()
    assert prepared.base_sha == head
    assert "stale mirror" in caplog.text


def test_prepared_checkout_survives_upstream_force_push_and_refresh(source_factory, remotes, tmp_path):
    up = Upstream(remotes, "demo")
    up.commit("a")
    doomed = up.commit("b")
    src = source_factory()
    src.refresh("demo")
    prepared = src.prepare("demo", dest=tmp_path / "dest")
    assert prepared.base_sha == doomed
    # rewrite upstream history: drop "b", add "c", force-push
    _git(up.work, "reset", "-q", "--hard", "HEAD~1")
    rewritten = up.commit("c")
    _git(up.bare, "reflog", "expire", "--expire=now", "--all")
    _git(up.bare, "gc", "-q", "--prune=now")
    assert src.refresh("demo") == rewritten
    proc = subprocess.run(["git", "-C", str(prepared.repo_root), "fsck"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert _git(prepared.repo_root, "rev-parse", "HEAD") == doomed


def test_repo_name_must_be_single_segment(source_factory, tmp_path):
    src = source_factory()
    for bad in ["../x", "a/b", "-x", ".."]:
        with pytest.raises(BadRequestError):
            src.prepare(bad, dest=tmp_path / "dest")


def test_factory_defaults_to_clone(monkeypatch):
    from am_dev_agent.adapters.repo_source.factory import build_repo_source

    monkeypatch.delenv("DEV_AGENT_REPO_SOURCE", raising=False)
    assert isinstance(build_repo_source(), CloneRepoSource)
    monkeypatch.setenv("DEV_AGENT_REPO_SOURCE", "mirror")
    assert isinstance(build_repo_source(), MirrorRepoSource)


def test_refresher_cli_all_continues_past_failures(remotes, tmp_path, monkeypatch, caplog):
    from am_dev_agent.mirror.__main__ import main

    Upstream(remotes, "good")
    Upstream(remotes, "nobranch", branch="develop")
    monkeypatch.setenv("DEV_AGENT_MIRROR_ROOT", str(tmp_path / "mirrors"))
    monkeypatch.setenv("DEV_AGENT_GIT_BASE_URL", remotes.as_uri())
    monkeypatch.setenv("DEV_AGENT_MIRROR_REPOS", "nobranch,good")
    assert main(["--all"]) == 1
    assert (tmp_path / "mirrors" / "good.git").is_dir()
    assert main(["--repo", "good"]) == 0


def _leftover_mirror(root: Path, name: str) -> Path:
    """An empty bare mirror with no refs, as a failed first refresh used to leave it."""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "--bare", f"{name}.git")
    return root / f"{name}.git"


def test_failed_first_refresh_leaves_no_mirror(remotes, tmp_path):
    src = MirrorRepoSource(root=tmp_path / "mirrors", base_url=remotes.as_uri())
    with pytest.raises(BadRequestError):
        src.refresh("gone")
    assert not src.mirror_path("gone").exists()


def test_failed_refresh_keeps_a_mirror_that_has_refs(remotes, tmp_path):
    Upstream(remotes, "demo")
    src = MirrorRepoSource(root=tmp_path / "mirrors", base_url=remotes.as_uri())
    src.refresh("demo")
    (remotes / "demo.git").rename(remotes / "moved.git")
    with pytest.raises(BadRequestError):
        src.refresh("demo")
    assert src.has("demo")


def test_refresher_cli_all_removes_leftover_mirror_and_passes(remotes, tmp_path, monkeypatch):
    from am_dev_agent.mirror.__main__ import main

    Upstream(remotes, "good")
    leftover = _leftover_mirror(tmp_path / "mirrors", "gone")
    monkeypatch.setenv("DEV_AGENT_MIRROR_ROOT", str(tmp_path / "mirrors"))
    monkeypatch.setenv("DEV_AGENT_GIT_BASE_URL", remotes.as_uri())
    monkeypatch.setenv("DEV_AGENT_MIRROR_REPOS", "good")
    assert main(["--all"]) == 0
    assert not leftover.exists()


@pytest.mark.parametrize("argv", [["--repo", "gone"], ["--all", "--repo", "gone"], ["--all"]])
def test_refresher_cli_named_missing_repo_still_fails(remotes, tmp_path, monkeypatch, argv):
    from am_dev_agent.mirror.__main__ import main

    _leftover_mirror(tmp_path / "mirrors", "gone")
    monkeypatch.setenv("DEV_AGENT_MIRROR_ROOT", str(tmp_path / "mirrors"))
    monkeypatch.setenv("DEV_AGENT_GIT_BASE_URL", remotes.as_uri())
    monkeypatch.setenv("DEV_AGENT_MIRROR_REPOS", "gone" if argv == ["--all"] else "")
    assert main(argv) == 1


def test_refresher_cli_missing_at_file_exits_nonzero(tmp_path, monkeypatch, remotes, caplog):
    from am_dev_agent.mirror.__main__ import main

    monkeypatch.setenv("DEV_AGENT_MIRROR_ROOT", str(tmp_path / "mirrors"))
    monkeypatch.setenv("DEV_AGENT_GIT_BASE_URL", remotes.as_uri())
    monkeypatch.setenv("DEV_AGENT_MIRROR_REPOS", f"@{tmp_path / 'nope.txt'}")
    caplog.set_level(logging.ERROR)
    assert main(["--all"]) == 1
    assert "nope.txt" in caplog.text


def test_refresher_cli_interval_loop_survives_bad_targets(tmp_path, monkeypatch, remotes):
    from am_dev_agent.mirror.__main__ import main

    Upstream(remotes, "good")
    listfile = tmp_path / "repos.txt"
    monkeypatch.setenv("DEV_AGENT_MIRROR_ROOT", str(tmp_path / "mirrors"))
    monkeypatch.setenv("DEV_AGENT_GIT_BASE_URL", remotes.as_uri())
    monkeypatch.setenv("DEV_AGENT_MIRROR_REPOS", f"@{listfile}")
    sleeps: list[float] = []

    def fake_sleep(sec: float) -> None:
        sleeps.append(sec)
        listfile.write_text("good  # the only repo\n", encoding="utf-8")  # appears after pass 1

    rc = main(["--all", "--interval", "5"], max_passes=2, sleep=fake_sleep)
    assert sleeps == [5.0]
    assert rc == 0  # last pass succeeded
    assert (tmp_path / "mirrors" / "good.git" / "dev-agent-refreshed").is_file()


def test_worktree_manager_accepts_prepared_repo_root(remotes, tmp_path):
    from am_dev_agent.adapters.git_worktree.manager import GitWorktreeManager

    up = Upstream(remotes, "demo")
    src = CloneRepoSource(base_url=remotes.as_uri(), prod_branches=["main"])
    prepared = src.prepare("demo", dest=tmp_path / "prepared" / "demo")
    mgr = GitWorktreeManager(root=tmp_path / "ws", enabled=True, base_branch="develop")
    info = mgr.create(
        repo="demo",
        session_id="code-1",
        task="add login",
        repo_root=prepared.repo_root,
        base_branch=prepared.base_branch,
    )
    assert info.repo_root == str(prepared.repo_root.resolve())
    assert info.base_sha == prepared.base_sha == _git(up.bare, "rev-parse", "refs/heads/main")
    assert _git(Path(info.worktree_path), "branch", "--show-current") == "feature/add-login"


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
