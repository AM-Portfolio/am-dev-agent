"""Mirror refresher: python -m am_dev_agent.mirror [--repo NAME] [--all] [--interval SEC]

--repo NAME   create the mirror if missing, then refresh it (repeatable)
--all         every repo in DEV_AGENT_MIRROR_REPOS plus every mirror already on disk
--interval    repeat every SEC seconds (default 0: one pass, for a Job or CronJob)

A failing repo is logged and does not stop the others; exit code 0 only if all succeeded.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time

from am_dev_agent.adapters.repo_source.mirror import MirrorRepoSource
from am_dev_agent.shared.config import mirror_repos
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("mirror")


def _targets(source: MirrorRepoSource, args: argparse.Namespace) -> list[str]:
    names: list[str] = list(args.repo or [])
    if args.all:
        names += mirror_repos() + source.mirrored_repos()
    return list(dict.fromkeys(n.strip() for n in names if n.strip()))


def run_once(source: MirrorRepoSource, repos: list[str]) -> bool:
    ok = True
    for repo in repos:
        try:
            source.refresh(repo)
        except Exception as exc:  # one bad repo must not stop the rest
            ok = False
            log.error("mirror refresh failed repo=%s err=%s", repo, exc)
    log.info("mirror pass done repos=%d ok=%s", len(repos), ok)
    return ok


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m am_dev_agent.mirror")
    parser.add_argument("--repo", action="append", help="catalog repo name (repeatable)")
    parser.add_argument("--all", action="store_true", help="all configured and existing mirrors")
    parser.add_argument("--interval", type=float, default=0.0, help="repeat every SEC seconds")
    args = parser.parse_args(argv)
    if not args.repo and not args.all:
        parser.print_usage(sys.stderr)
        return 2
    source = MirrorRepoSource()
    try:
        while True:
            repos = _targets(source, args)
            ok = run_once(source, repos)
            if args.interval <= 0:
                return 0 if ok else 1
            time.sleep(args.interval)
    finally:
        source.git.close()


def cli() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s"
    )
    raise SystemExit(main())


if __name__ == "__main__":
    cli()
