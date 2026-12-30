"""Mirror refresher: python -m am_dev_agent.mirror [--repo NAME] [--all] [--interval SEC]

--repo NAME   create the mirror if missing, then refresh it (repeatable)
--all         every repo in DEV_AGENT_MIRROR_REPOS plus every mirror already on disk
--interval    repeat every SEC seconds (default 0: one pass, for a Job or CronJob)

A failing repo is logged and does not stop the others; exit code 0 only if all succeeded.
An empty leftover mirror that is only on disk (not named) and has no upstream repo is
removed and does not count as a failure.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Callable

from am_dev_agent.adapters.repo_source.gitcmd import is_missing_repo
from am_dev_agent.adapters.repo_source.mirror import MirrorRepoSource
from am_dev_agent.shared.config import mirror_repos
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("mirror")


def _targets(source: MirrorRepoSource, args: argparse.Namespace) -> tuple[list[str], set[str]]:
    """(repos to refresh, the ones asked for by --repo or DEV_AGENT_MIRROR_REPOS)."""
    named: list[str] = list(args.repo or [])
    on_disk: list[str] = []
    if args.all:
        named += mirror_repos()
        on_disk = source.mirrored_repos()
    named = [n.strip() for n in named if n.strip()]
    return list(dict.fromkeys(named + on_disk)), set(named)


def run_once(source: MirrorRepoSource, repos: list[str], named: set[str]) -> bool:
    ok = True
    for repo in repos:
        leftover = False
        try:
            leftover = repo not in named and source.is_empty(repo)
            source.refresh(repo)
        except Exception as exc:  # one bad repo must not stop the rest
            if leftover and is_missing_repo(exc):  # refresh() removed the empty mirror
                log.warning("mirror leftover skipped repo=%s: no upstream repo", repo)
                continue
            ok = False
            log.error("mirror refresh failed repo=%s err=%s", repo, exc)
    log.info("mirror pass done repos=%d ok=%s", len(repos), ok)
    return ok


def main(
    argv: list[str] | None = None,
    *,
    max_passes: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Exit code reflects the last pass. max_passes/sleep exist for tests."""
    parser = argparse.ArgumentParser(prog="python -m am_dev_agent.mirror")
    parser.add_argument("--repo", action="append", help="catalog repo name (repeatable)")
    parser.add_argument("--all", action="store_true", help="all configured and existing mirrors")
    parser.add_argument("--interval", type=float, default=0.0, help="repeat every SEC seconds")
    args = parser.parse_args(argv)
    if not args.repo and not args.all:
        parser.print_usage(sys.stderr)
        return 2
    source = MirrorRepoSource()
    passes = 0
    try:
        while True:
            passes += 1
            try:
                repos, named = _targets(source, args)
            except Exception as exc:  # e.g. a missing @file; the loop must survive
                log.error("mirror target list failed err=%s", exc)
                ok = False
            else:
                ok = run_once(source, repos, named)
            if args.interval <= 0 or (max_passes is not None and passes >= max_passes):
                return 0 if ok else 1
            sleep(args.interval)
    finally:
        source.git.close()


def cli() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s"
    )
    raise SystemExit(main())


if __name__ == "__main__":
    cli()
