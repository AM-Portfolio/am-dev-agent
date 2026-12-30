"""What the coding CLI may see of the worker's environment.

The worker holds credentials for its own stores and for git pushes; the CLI runs
arbitrary tool calls and must never see them. Its own vendor login (for example the
Anthropic key) is not touched.
"""

from __future__ import annotations

import ctypes
import sys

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
_PREFIXES = ("VAULT", "AWS_", "DEV_AGENT_PG_", "DEV_AGENT_REDIS_", "PGPASS")
_SUFFIXES = ("_SECRET", "_TOKEN", "_PASSWORD", "_PASS", "_PWD", "_DSN")
# The coding CLIs' own logins (claude, codex, gemini/antigravity): always passed through.
KEEP = frozenset({
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_PROJECT", "GOOGLE_GENAI_USE_VERTEXAI",
    # Bedrock (CLAUDE_CODE_USE_BEDROCK) needs region/profile; AWS keys are still scrubbed.
    "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE",
})


def _drop(name: str) -> bool:
    key = name.upper()
    if key in KEEP:
        return False
    return key in _NAMES or key.startswith(_PREFIXES) or key.endswith(_SUFFIXES)


_PR_SET_DUMPABLE = 4


def hide_process_from_cli() -> bool:
    """Stop the CLI (same uid) reading this worker's environment or memory through /proc.

    A scrubbed child environment is not enough: the parent still holds the secrets.
    Linux only; False when it could not be applied.
    """
    if not sys.platform.startswith("linux"):
        return False
    return ctypes.CDLL(None).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) == 0


def scrub_cli_env(env: dict[str, str]) -> dict[str, str]:
    """A copy of `env` without worker credentials (vendor CLI logins kept)."""
    return {k: v for k, v in env.items() if not _drop(k)}
