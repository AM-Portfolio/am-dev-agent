"""One-shot op Job: `python -m am_dev_agent.worker.run_op rebase <session_id> --seq <n>`.

Launched by the API in remote execution (MergeManager.rebase_session), which first sets
the session's op marker (op_running=<op>, op_seq=<n>). The Job does its work only while
that marker is still its own, and clears it when done, with the outcome in op_result.

rebase: check out the session's pushed branch from the repo source, rebase it onto the
production branch, and push it back with --force-with-lease to the session's own branch
only. A conflict aborts the rebase and records the files; nothing is pushed. Production
branches are refused outright. Merge itself stays human-only and is not an op.

Only git runs here, through the repo source's GitRunner (the token reaches git through
its askpass helper only; never in arguments or logs). No coding CLI, no API startup
checks, no registry paths.

Exit codes: 0 outcome recorded (rebased, up to date or conflict), 1 refused or failed
(also recorded), 2 bad usage, 11 store unavailable, 12 not this Job's attempt.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from am_dev_agent.adapters.coding.op_marker import protected_branches
from am_dev_agent.adapters.repo_source.gitcmd import check_branch_name, check_repo_name
from am_dev_agent.adapters.repo_source.port import remove_tree
from am_dev_agent.shared.errors import BadRequestError, ConflictError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("worker.run_op")

EXIT_DONE = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_STORE_UNAVAILABLE = 11
EXIT_NOT_CLAIMABLE = 12

OPS = ("rebase",)
_GIT_ID = ["-c", "user.name=am-dev-agent", "-c", "user.email=am-dev-agent@localhost"]
_NET_TIMEOUT = 300.0
_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


class OpRefused(BadRequestError):
    """The op would touch something it must never touch (a production or foreign branch)."""


@dataclass
class OpDeps:
    store: Any
    repo_source: Any
    git: Any  # GitRunner (askpass auth)
    workspace_root: Path
    prod_branches: list[str]
    tracker: Any = None  # ChangeTracker; built when None
    clock: Callable[[], float] = time.time
    # A shallow checkout whose fork point is outside the window is deepened by these
    # steps, then unshallowed; without a common ancestor the op refuses to rebase.
    deepen_steps: tuple[int, ...] = (50, 200, 1000)


# ---------------------------------------------------------------- guards


def refuse_unsafe_target(branch: str | None, *, session_branch: str | None, prod_branches: list[str]) -> str:
    """The branch an op may rewrite: the session's own, never a production branch."""
    if not branch:
        raise OpRefused("session has no branch to rebase")
    ref = check_branch_name(branch)
    name = ref.removeprefix("refs/heads/")
    if name.casefold() in protected_branches(prod_branches):  # configured + main/master
        raise OpRefused(f"refusing to rewrite production branch {name}")
    if not session_branch or name != session_branch:
        raise OpRefused(f"branch {name} is not the session's own branch ({session_branch or '-'})")
    return name


def force_push_session_branch(
    git: Any,
    cwd: Path,
    *,
    branch: str,
    session_branch: str | None,
    expected_sha: str,
    prod_branches: list[str],
    timeout: float = _NET_TIMEOUT,
) -> None:
    """--force-with-lease push of HEAD to the session's own branch; refuses anything else."""
    name = refuse_unsafe_target(branch, session_branch=session_branch, prod_branches=prod_branches)
    head = git.run(["symbolic-ref", "-q", "--short", "HEAD"], cwd=cwd, check=False).strip()
    if head != name:
        raise OpRefused(f"checkout is on {head or 'a detached HEAD'}, not {name}")
    if not _SHA.match(expected_sha or ""):
        raise OpRefused(f"no expected remote sha for {name}")
    git.run(
        ["push", "-q", f"--force-with-lease={name}:{expected_sha}", "origin", f"HEAD:refs/heads/{name}"],
        cwd=cwd, network=True, timeout=timeout,
    )


# ---------------------------------------------------------------- rebase


def rebase_branch(session: Any, *, deps: OpDeps, dest: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """(op_result fields, session fields). Raises OpRefused before touching a wrong branch."""
    branch = refuse_unsafe_target(
        session.branch, session_branch=session.branch, prod_branches=deps.prod_branches
    )
    repo = check_repo_name(session.repo or "")
    git = deps.git
    prepared = deps.repo_source.prepare(repo, dest=dest, branch=branch)
    prod, prod_sha, cwd = prepared.base_branch, prepared.base_sha, Path(prepared.repo_root)
    guard = [*deps.prod_branches, prod]
    refuse_unsafe_target(branch, session_branch=session.branch, prod_branches=guard)

    expected = git.run(["rev-parse", f"refs/remotes/origin/{branch}"], cwd=cwd)
    git.run(["checkout", "-q", branch], cwd=cwd)
    # Without the real fork point, rebase would replay commits production already has.
    ensure_merge_base(git, cwd, branch=branch, prod=prod, steps=deps.deepen_steps)
    prod_sha = git.run(["rev-parse", f"refs/remotes/origin/{prod}"], cwd=cwd)  # a deepen may move it
    base = {"base_branch": prod, "base_sha": prod_sha, "previous_head": expected}
    try:  # network: a blobless checkout fetches missing blobs while replaying
        git.run([*_GIT_ID, "rebase", "-q", f"refs/remotes/origin/{prod}"], cwd=cwd,
                network=True, timeout=_NET_TIMEOUT)
    except BadRequestError:
        files = _conflict_files(git, cwd)
        git.run(["rebase", "--abort"], cwd=cwd, check=False)
        if not files:
            raise
        log.warning("rebase conflict session_id=%s files=%s", session.id, files)
        return {"status": "rebase_conflict", "files": files, "head": expected, **base}, {}

    head = git.run(["rev-parse", "HEAD"], cwd=cwd)
    status = "up_to_date"
    if head != expected:
        current = deps.store.get(session.id)  # the store's branch right now, not our copy
        force_push_session_branch(
            git, cwd, branch=branch, session_branch=getattr(current, "branch", None),
            expected_sha=expected, prod_branches=guard,
        )
        status = "rebased"
    # rebase_required is removed from the record as it is when written, never from our copy.
    fields: dict[str, Any] = {"base_sha": prod_sha, **_changes(deps, cwd, prod_sha)}
    return {"status": status, "head": head, "drop_flags": ["rebase_required"], **base}, fields


def _merge_base(git: Any, cwd: Path, prod: str) -> str:
    return git.run(["merge-base", "HEAD", f"refs/remotes/origin/{prod}"], cwd=cwd, check=False)


def _is_shallow(git: Any, cwd: Path) -> bool:
    return git.run(["rev-parse", "--is-shallow-repository"], cwd=cwd, check=False) == "true"


def ensure_merge_base(git: Any, cwd: Path, *, branch: str, prod: str, steps: tuple[int, ...]) -> str:
    """The fork point of HEAD and origin/<prod>, deepening a shallow checkout to find it."""
    found = _merge_base(git, cwd, prod)
    refspecs = [f"+refs/heads/{b}:refs/remotes/origin/{b}" for b in (prod, branch)]
    for depth in steps:
        if found or not _is_shallow(git, cwd):
            break
        log.info("no merge base for %s in the shallow checkout; deepening by %s", branch, depth)
        git.run(["fetch", "-q", "--no-tags", f"--deepen={depth}", "origin", *refspecs],
                cwd=cwd, network=True, timeout=_NET_TIMEOUT)
        found = _merge_base(git, cwd, prod)
    if not found and _is_shallow(git, cwd):
        log.info("still no merge base for %s; fetching full history", branch)
        git.run(["fetch", "-q", "--no-tags", "--unshallow", "origin", *refspecs],
                cwd=cwd, network=True, timeout=_NET_TIMEOUT)
        found = _merge_base(git, cwd, prod)
    if not found:
        raise BadRequestError(
            f"no common ancestor between {branch} and {prod} even with full history; not rebasing"
        )
    return found


def _conflict_files(git: Any, cwd: Path) -> list[str]:
    out = git.run(["diff", "--name-only", "--diff-filter=U"], cwd=cwd, check=False)
    return sorted({line.strip() for line in out.splitlines() if line.strip()})


def _changes(deps: OpDeps, cwd: Path, base_sha: str) -> dict[str, Any]:
    """changed_files / symbols / contracts of the rebased branch (best effort)."""
    try:
        git = deps.git
        names = git.run(["diff", "--name-only", f"{base_sha}...HEAD"], cwd=cwd, network=True,
                        timeout=_NET_TIMEOUT)
        diff = git.run(["diff", f"{base_sha}...HEAD"], cwd=cwd, network=True, log_output=False,
                       timeout=_NET_TIMEOUT)
        tracker = deps.tracker
        if tracker is None:
            from am_dev_agent.adapters.change_tracker.tracker import ChangeTracker

            tracker = ChangeTracker()
        cs = tracker.scan(
            worktree_path=str(cwd),
            files_override=[n for n in names.splitlines() if n.strip()],
            diff_text=diff,
        )
    except Exception:  # noqa: BLE001 - the rebase itself is done; keep the old sets
        log.warning("change scan after rebase failed", exc_info=True)
        return {}
    return {
        "changed_files": list(cs.files),
        "touched_symbols": list(cs.symbols),
        "touched_contracts": list(cs.contracts),
    }


# ---------------------------------------------------------------- op runner


def run_op(op: str, session_id: str, *, seq: int, deps: OpDeps) -> int:
    if op not in OPS:
        log.error("unknown op %r session_id=%s", op, session_id)
        return EXIT_USAGE
    try:
        session = deps.store.get(session_id)
    except Exception:  # noqa: BLE001
        log.exception("store unavailable op=%s session_id=%s", op, session_id)
        return EXIT_STORE_UNAVAILABLE
    if session is None or session.op_running != op or session.op_seq != seq:
        log.info(
            "op not ours op=%s seq=%s session_id=%s marker=%s/%s", op, seq, session_id,
            getattr(session, "op_running", None), getattr(session, "op_seq", None),
        )
        return EXIT_NOT_CLAIMABLE

    dest = Path(deps.workspace_root) / "_op" / f"{session_id}-a{seq}"
    code = EXIT_DONE
    fields: dict[str, Any] = {}
    try:
        result, fields = rebase_branch(session, deps=deps, dest=dest)
    except OpRefused as exc:
        log.error("rebase refused session_id=%s: %s", session_id, exc)
        result, code = {"status": "refused", "error": str(exc)[:500]}, EXIT_ERROR
    except Exception as exc:  # noqa: BLE001 - record it; the marker must still clear
        log.exception("rebase failed session_id=%s", session_id)
        result, code = {"status": "failed", "error": f"{type(exc).__name__}: {str(exc)[:400]}"}, EXIT_ERROR
    finally:
        remove_tree(dest)

    drop_flags = result.pop("drop_flags", [])
    result = {"op": op, "seq": seq, "branch": session.branch, "at": deps.clock(), **result}
    line = f"op {op} #{seq}: {result['status']}"
    if result.get("files"):
        line += f" files={result['files']}"
    if result.get("head"):
        line += f" head={str(result['head'])[:12]}"
    fields = {**fields, "op_running": None, "op_started_at": None, "op_result": result}
    recorded = _record(deps.store, session_id, op, seq, fields, drop_flags, line)
    if recorded != EXIT_DONE:
        return recorded
    log.info("op done session_id=%s %s", session_id, line)
    return code


_RECORD_TRIES = 3


def _record(
    store: Any, sid: str, op: str, seq: int, fields: dict[str, Any], drop_flags: list[str], line: str
) -> int:
    """Write the outcome and clear the marker. Flags are edited on the fresh record and
    compare-and-set on the list, so a flag a peer added during the op survives."""
    marker = {"op_running": op, "op_seq": seq}
    for _ in range(_RECORD_TRIES):
        write, guard = dict(fields), dict(marker)
        try:
            if drop_flags:
                current = store.get(sid)
                if current is None:
                    return EXIT_NOT_CLAIMABLE
                write["flags"] = [f for f in current.flags if f not in drop_flags]
                guard["flags"] = list(current.flags)
            store.patch(sid, write, expect_fields=guard, append_logs=[line])
            return EXIT_DONE
        except ConflictError:
            try:
                current = store.get(sid)
            except Exception:  # noqa: BLE001
                current = None
            if current is None or current.op_running != op or current.op_seq != seq:
                log.warning("op marker moved session_id=%s seq=%s; outcome not recorded", sid, seq)
                return EXIT_NOT_CLAIMABLE
            continue  # only the flags moved: edit them again
        except Exception:  # noqa: BLE001
            log.exception("op outcome not recorded session_id=%s", sid)
            return EXIT_STORE_UNAVAILABLE
    log.error("op outcome not recorded session_id=%s: record kept changing", sid)
    return EXIT_STORE_UNAVAILABLE


# ---------------------------------------------------------------- wiring


def build_op_deps() -> OpDeps:
    """Real adapters from DEV_AGENT_* config: store and repo source only."""
    from am_dev_agent.adapters.repo_source.factory import build_repo_source
    from am_dev_agent.adapters.repo_source.gitcmd import GitRunner
    from am_dev_agent.adapters.session_store.factory import build_session_store
    from am_dev_agent.shared import config

    repo_source = build_repo_source()  # its GitRunner reads GIT_TOKEN once, here
    return OpDeps(
        store=build_session_store(),
        repo_source=repo_source,
        git=getattr(repo_source, "git", None) or GitRunner(),
        workspace_root=Path(config.workspace_root()),
        prod_branches=config.prod_branches(),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m am_dev_agent.worker.run_op")
    parser.add_argument("op", choices=OPS)
    parser.add_argument("session_id")
    parser.add_argument("--seq", type=int, required=True, help="the session's op_seq")
    args = parser.parse_args(argv)

    from am_dev_agent.shared import dotenv_load
    from am_dev_agent.shared.logging_setup import configure_logging

    dotenv_load.load_dotenv_once()
    configure_logging("worker")
    try:
        deps = build_op_deps()
    except Exception:  # noqa: BLE001 - the API retakes a stale marker
        log.exception("op cannot build its stores session_id=%s", args.session_id)
        return EXIT_STORE_UNAVAILABLE
    return run_op(args.op, args.session_id, seq=args.seq, deps=deps)


if __name__ == "__main__":
    sys.exit(main())
