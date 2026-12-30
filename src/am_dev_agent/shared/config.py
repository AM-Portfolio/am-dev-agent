"""DEV_AGENT_* configuration."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import quote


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


def temporal_target() -> str:
    return (
        env("DEV_AGENT_TEMPORAL_TARGET")
        or env("TEMPORAL_HOST")
        or "localhost:7233"
    )


def temporal_namespace() -> str:
    return (
        env("DEV_AGENT_TEMPORAL_NAMESPACE")
        or env("TEMPORAL_NAMESPACE")
        or "default"
    )


def temporal_task_queue() -> str:
    return (
        env("DEV_AGENT_TEMPORAL_TASK_QUEUE")
        or env("TEMPORAL_TASK_QUEUE")
        or "am-dev-agent"
    )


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
    if raw in {"pg", "postgres"}:
        return "pg"
    return "memory"


def work_store_mode() -> str:
    """DEV_AGENT_WORK_STORE (memory | pg); unset or unknown follows the session store
    (pg when DEV_AGENT_SESSION_STORE is pg, else memory)."""
    raw = env("DEV_AGENT_WORK_STORE", "").lower()
    if raw in {"pg", "postgres"}:
        return "pg"
    if raw == "memory":
        return "memory"
    return "pg" if session_store_mode() == "pg" else "memory"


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


def profiles_catalog_root() -> Path:
    """Role profiles installed by amctl, next to the skills folder by default."""
    raw = env("DEV_AGENT_PROFILES_ROOT")
    if raw:
        return Path(raw).expanduser().resolve()
    return (skills_catalog_root().parent / "profiles").resolve()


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


def _choice(name: str, allowed: tuple[str, ...], default: str) -> str:
    raw = env(name, default).lower()
    return raw if raw in allowed else default


def _int_min(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(env(name, str(default))))
    except ValueError:
        return default


def pg_url() -> str:
    return env("DEV_AGENT_PG_URL")


def pg_connect_timeout_sec() -> int:
    return _int_min("DEV_AGENT_PG_CONNECT_TIMEOUT_SEC", 10, 1)


def pg_statement_timeout_ms() -> int:
    """Server-side cap on one statement (0 disables)."""
    return _int_min("DEV_AGENT_PG_STATEMENT_TIMEOUT_MS", 10000, 0)


def redis_url() -> str:
    """DEV_AGENT_REDIS_URL, else built from HOST/PORT/PASSWORD/DB (password-only auth)."""
    direct = env("DEV_AGENT_REDIS_URL")
    if direct:
        return direct
    host_name = env("DEV_AGENT_REDIS_HOST")
    if not host_name:
        return ""
    port = _int_min("DEV_AGENT_REDIS_PORT", 6379, 1)
    db = _int_min("DEV_AGENT_REDIS_DB", 5, 0)
    username = env("DEV_AGENT_REDIS_USERNAME")
    password = env("DEV_AGENT_REDIS_PASSWORD")
    if password:
        user_part = quote(username, safe="") if username else ""
        auth = f"{user_part}:{quote(password, safe='')}@"
    else:
        auth = ""
    return f"redis://{auth}{host_name}:{port}/{db}"


def _float_min(name: str, default: float, minimum: float) -> float:
    try:
        return max(minimum, float(env(name) or default))
    except ValueError:
        return default


def sse_idle_sec() -> float:
    """Seconds without new events before an SSE stream ends."""
    return _float_min("DEV_AGENT_SSE_IDLE_SEC", 60.0, 0.0)


def sse_keepalive_sec() -> float:
    return _float_min("DEV_AGENT_SSE_KEEPALIVE_SEC", 15.0, 0.0)


def event_log_mode() -> str:
    return _choice("DEV_AGENT_EVENT_LOG", ("fs", "pg"), "fs")


def queue_mode() -> str:
    return _choice("DEV_AGENT_QUEUE", ("memory", "redis"), "memory")


def lease_mode() -> str:
    return _choice("DEV_AGENT_LEASE", ("memory", "redis"), "memory")


def execution_mode() -> str:
    return _choice("DEV_AGENT_EXECUTION", ("inprocess", "remote"), "inprocess")


def dispatch_interval_sec() -> float:
    """Seconds between dispatch-loop passes in remote execution mode."""
    return _float_min("DEV_AGENT_DISPATCH_INTERVAL_SEC", 2.0, 0.1)


def dispatch_max_attempts() -> int:
    """Failed launches of one session before it is paused with dispatch_failed."""
    return _int_min("DEV_AGENT_DISPATCH_MAX_ATTEMPTS", 5, 1)


def worker_image() -> str:
    """Image of the Job-launched worker (remote mode); no default, deploy must set it."""
    return env("DEV_AGENT_WORKER_IMAGE")


def worker_namespace() -> str:
    return env("DEV_AGENT_WORKER_NAMESPACE", "am-dev-agent") or "am-dev-agent"


def worker_service_account() -> str:
    return env("DEV_AGENT_WORKER_SERVICE_ACCOUNT", "am-backend-sa") or "am-backend-sa"


def worker_secret_name() -> str:
    """Kubernetes Secret the worker reads its credentials from (secretKeyRef only)."""
    return (
        env("DEV_AGENT_WORKER_SECRET")
        or env("DEV_AGENT_WORKER_SECRET_NAME")
        or "am-dev-agent-worker-secrets"
    )


def cli_home_per_cli() -> bool:
    """One login volume per CLI (<DEV_AGENT_CLI_HOME_PVC>-<cli>) instead of one shared volume.

    Off by default: live dev has the one shared volume. Turn it on only after the per-CLI
    volumes exist (empty, then the logins copied over); no manifest in the repo declares them.
    """
    return env("DEV_AGENT_CLI_HOME_PER_CLI").lower() in {"1", "true", "yes", "on"}


def mirror_pvc() -> str:
    """PVC holding the repo mirrors, mounted into worker and mirror Jobs; "" = none."""
    return env("DEV_AGENT_MIRROR_PVC")


def lease_ttl_sec() -> int:
    return _int_min("DEV_AGENT_LEASE_TTL_SEC", 60, 5)


def max_auto_resumes() -> int:
    """DEV_AGENT_MAX_AUTO_RESUMES: automatic resumes after a lost worker (default 2);
    compared with resume_count, which also counts manual resumes."""
    return _int_min("DEV_AGENT_MAX_AUTO_RESUMES", 2, 0)


def reap_interval_sec() -> float:
    """Seconds between reaper passes on the dispatch thread (remote execution)."""
    return _float_min("DEV_AGENT_REAP_INTERVAL_SEC", 15.0, 0.1)


def reap_grace_sec() -> float:
    """A running session without a lease is reaped only this long after its last write."""
    return _float_min("DEV_AGENT_REAP_GRACE_SEC", 2.0 * lease_ttl_sec(), 0.0)


def reap_queued_age_sec() -> float:
    """A queued session in no queue set is re-admitted this long after its last write."""
    return _float_min("DEV_AGENT_REAP_QUEUED_AGE_SEC", 120.0, 0.0)


def autosave_sec() -> float:
    """Seconds between worker WIP commit + push of a dirty tree (work lost on pod death)."""
    return _float_min("DEV_AGENT_AUTOSAVE_SEC", 120.0, 10.0)


def worker_stop_grace_sec() -> float:
    """Seconds a worker gets to stop on SIGTERM; keep below the pod's termination grace."""
    return _float_min("DEV_AGENT_WORKER_STOP_GRACE_SEC", 20.0, 1.0)


def min_free_gb() -> float:
    """Free disk on the worker workspace below which a worker refuses to start a session."""
    return _float_min("DEV_AGENT_MIN_FREE_GB", 2.0, 0.0)


def repo_source_mode() -> str:
    """Where workers get a repo checkout: plain clone (default) or the VPS mirror."""
    return _choice("DEV_AGENT_REPO_SOURCE", ("mirror", "clone"), "clone")


def mirror_root() -> Path:
    raw = env("DEV_AGENT_MIRROR_ROOT")
    if raw:
        return Path(raw).expanduser().resolve()
    return (Path.home() / ".asrax" / "dev-agent" / "mirrors").resolve()


def mirror_max_age_sec() -> int:
    """A mirror older than this is refreshed once before prepare."""
    return _int_min("DEV_AGENT_MIRROR_MAX_AGE_SEC", 300, 0)


def prod_branches() -> list[str]:
    """Production branch candidates in order; the first that exists on the remote wins."""
    raw = env("DEV_AGENT_PROD_BRANCHES", "main,master") or "main,master"
    names = [n.strip() for n in raw.split(",") if n.strip()]
    return names or ["main", "master"]


def git_base_url() -> str:
    """Remote base, e.g. https://github.com/<org>; repo URL is <base>/<repo>.git. No credentials."""
    return env("DEV_AGENT_GIT_BASE_URL").rstrip("/")


def mirror_repos() -> list[str]:
    """DEV_AGENT_MIRROR_REPOS: comma list, or @path to a file (commas/newlines, # comments)."""
    raw = env("DEV_AGENT_MIRROR_REPOS")
    if raw.startswith("@"):
        path = Path(raw[1:]).expanduser()
        lines = path.read_text(encoding="utf-8").splitlines()
        raw = ",".join(line.split("#", 1)[0] for line in lines)
    out: list[str] = []
    for name in raw.split(","):
        name = name.strip()
        if name and name not in out:
            out.append(name)
    return out
