"""Build the repo source from DEV_AGENT_REPO_SOURCE (clone | mirror)."""

from __future__ import annotations

from am_dev_agent.adapters.repo_source.port import RepoSourcePort
from am_dev_agent.shared.config import repo_source_mode


def build_repo_source() -> RepoSourcePort:
    if repo_source_mode() == "mirror":
        from am_dev_agent.adapters.repo_source.mirror import MirrorRepoSource

        return MirrorRepoSource()
    from am_dev_agent.adapters.repo_source.clone import CloneRepoSource

    return CloneRepoSource()
