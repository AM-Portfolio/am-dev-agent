"""DEV_AGENT_* configuration."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def enabled_backends() -> set[str] | None:
    """Backends allowed to run sessions, from DEV_AGENT_ENABLED_BACKENDS (comma list).

    Unset/empty = no restriction (all registered backends). Set it to pin a deployment
    to one CLI, e.g. "claude-code", so sessions never use the others.
    """
    raw = env("DEV_AGENT_ENABLED_BACKENDS")
    names = {n.strip().lower() for n in raw.split(",") if n.strip()}
    return names or None


def backend_enabled(backend_id: str) -> bool:
    allowed = enabled_backends()
    return allowed is None or backend_id.lower() in allowed


def hub_enabled() -> bool:
    """The MCP Hub is wired for dev only; preprod and prod set DEV_AGENT_MCP_HUB_ENABLED=0."""
    return env("DEV_AGENT_MCP_HUB_ENABLED", "1").lower() not in {"0", "false", "no", "off"}


def hub_sse_url() -> str:
    """Hub SSE URL, or "" when the Hub is disabled (never falls back to dev in prod)."""
    if not hub_enabled():
        return ""
    return (
        env("DEV_AGENT_MCP_HUB_SSE")
        or env("ASRAX_MCP_URL")
        or "https://am-dev.asrax.in/hub/sse"
    )


def catalog_policy() -> dict[str, Any]:
    return {
        "sync": "skills+rules",
        "mcp": "hub-only" if hub_enabled() else "none",
        "secrets": "vault",
        "hubUrl": hub_sse_url(),
        "hostLaunchers": False,
        "merge": "human-only",
        "isolation": "worktree-per-session",
    }


def coding_dry_run() -> bool:
    raw = env("DEV_AGENT_CODING_DRY_RUN", "1").lower()
    return raw not in {"0", "false", "no", "off"}


def bypass_auth() -> bool:
    return env("DEV_AGENT_BYPASS_AUTH") == "1"


def host(port_default: int = 8095) -> tuple[str, int]:
    return env("DEV_AGENT_HOST", "0.0.0.0"), int(env("DEV_AGENT_PORT", str(port_default)))


def workspace_root() -> Path:
    raw = env("DEV_AGENT_WORKSPACE_ROOT")
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".asrax" / "dev-agent-workspaces").resolve()


def worktree_enabled() -> bool:
    raw = env("DEV_AGENT_WORKTREE_ENABLED", "1").lower()
    return raw not in {"0", "false", "no", "off"}


def repo_parallel_max() -> int:
    try:
        return max(1, int(env("DEV_AGENT_REPO_PARALLEL_MAX", "3")))
    except ValueError:
        return 3


def temporal_enabled() -> bool:
    raw = env("DEV_AGENT_TEMPORAL_ENABLED", "0").lower()
    return raw in {"1", "true", "yes", "on"}


def default_base_branch() -> str:
    return env("DEV_AGENT_BASE_BRANCH", "develop") or "develop"


def cache_dir() -> Path:
    raw = env("DEV_AGENT_CACHE_DIR")
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".asrax" / "dev-agent" / "cache").resolve()


def cache_ttl_sec() -> int:
    try:
        return max(60, int(env("DEV_AGENT_CACHE_TTL_SEC", str(24 * 3600))))
    except ValueError:
        return 24 * 3600


def chat_memory_seed_enabled() -> bool:
    raw = env("DEV_AGENT_CHAT_MEMORY_SEED", "1").lower()
    return raw not in {"0", "false", "no", "off"}


def chat_memory_max_tokens() -> int:
    try:
        return max(64, min(4000, int(env("DEV_AGENT_CHAT_MEMORY_MAX_TOKENS", "800"))))
    except ValueError:
        return 800


def default_autonomy() -> str:
    raw = env("DEV_AGENT_AUTONOMY", "recommend").lower()
    if raw in {"ask_always", "recommend", "autonomous"}:
        return raw
    return "recommend"


def ask_wait_timeout_sec() -> int:
    try:
        return max(60, int(env("DEV_AGENT_ASK_TIMEOUT_SEC", "1800")))
    except ValueError:
        return 1800


def session_store_mode() -> str:
    raw = env("DEV_AGENT_SESSION_STORE", "memory").lower()
    if raw in {"fs", "filesystem", "file"}:
        return "fs"
    return "memory"


def global_parallel_max() -> int:
    try:
        return max(1, int(env("DEV_AGENT_GLOBAL_PARALLEL_MAX", "8")))
    except ValueError:
        return 8


def queue_max() -> int:
    try:
        return max(1, int(env("DEV_AGENT_QUEUE_MAX", "2000")))
    except ValueError:
        return 2000


def disk_watermark_mb() -> int:
    try:
        return max(100, int(env("DEV_AGENT_DISK_WATERMARK_MB", "2048")))
    except ValueError:
        return 2048


def worktree_idle_days() -> int:
    try:
        return max(1, int(env("DEV_AGENT_WORKTREE_IDLE_DAYS", "7")))
    except ValueError:
        return 7


def delete_branch_on_merge() -> bool:
    raw = env("DEV_AGENT_DELETE_BRANCH_ON_MERGE", "0").lower()
    return raw in {"1", "true", "yes", "on"}


def webhook_secret() -> str:
    return env("DEV_AGENT_WEBHOOK_SECRET")


def mcp_enabled() -> bool:
    """Expose FastMCP at /mcp (default on when the mcp extra is installed)."""
    raw = env("DEV_AGENT_MCP_ENABLED", "1").lower()
    return raw not in {"0", "false", "no", "off"}


def webhook_max_body() -> int:
    try:
        return max(1024, int(env("DEV_AGENT_WEBHOOK_MAX_BODY", str(256 * 1024))))
    except ValueError:
        return 256 * 1024


def skills_catalog_root() -> Path:
    raw = env("DEV_AGENT_SKILLS_ROOT")
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".asrax" / "skills").resolve()


def _truthy(raw: str) -> bool:
    return raw.lower() in {"1", "true", "yes", "on"}


def file_log_enabled() -> bool:
    """Write rotating process logs under logs/ (local dig tracing; default off)."""
    return _truthy(env("DEV_AGENT_FILE_LOG", "0"))


def log_level() -> int:
    import logging

    name = env("DEV_AGENT_LOG_LEVEL", "INFO").upper() or "INFO"
    return getattr(logging, name, logging.INFO)


def repo_root() -> Path:
    """Repo root containing pyproject.toml (falls back to CWD)."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return Path.cwd().resolve()


def log_dir() -> Path:
    raw = env("DEV_AGENT_LOG_DIR")
    if raw:
        return Path(raw).expanduser().resolve()
    return (repo_root() / "logs").resolve()
