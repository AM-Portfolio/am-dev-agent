"""What the coding CLI may see of the worker's environment.

The worker holds credentials for its own stores and for git pushes; the CLI runs
arbitrary tool calls and must never see them. Its own vendor login (for example the
Anthropic key) is not touched.
"""

from __future__ import annotations

from am_dev_agent.adapters.dispatch.job_manifest import SECRET_KEYS

_NAMES = frozenset(
    {name for name, _optional in SECRET_KEYS}
    | {
        "DEV_AGENT_PG_URL",
        "DEV_AGENT_REDIS_URL",
        "DEV_AGENT_REDIS_PASSWORD",
        "DEV_AGENT_WEBHOOK_SECRET",
        "DEV_AGENT_TEST_PG_URL",
        "DEV_AGENT_TEST_REDIS_URL",
        "GIT_TOKEN",
        "GIT_ASKPASS",
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "KUBECONFIG",
    }
)
_PREFIXES = ("VAULT_", "DEV_AGENT_PG_", "DEV_AGENT_REDIS_", "PGPASS", "AWS_SECRET")


def scrub_cli_env(env: dict[str, str]) -> dict[str, str]:
    """A copy of `env` without worker credentials."""
    return {
        k: v
        for k, v in env.items()
        if k.upper() not in _NAMES and not k.upper().startswith(_PREFIXES)
    }
