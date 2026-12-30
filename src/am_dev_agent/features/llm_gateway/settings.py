"""Gateway settings from DEV_AGENT_GATEWAY_* env. No secrets live in code; the key comes from Vault."""

from __future__ import annotations

from pathlib import Path

from am_dev_agent.adapters.coding.base import which_any
from am_dev_agent.shared.config import env

KNOWN_BACKENDS = ("cursor", "antigravity", "claude")
# Claude is NOT in the default order: Anthropic's terms do not allow a Pro/Max login to power a
# service. Add "claude" to DEV_AGENT_GATEWAY_BACKENDS only if the owner accepts that risk.
DEFAULT_BACKENDS = "cursor,antigravity"
_BINARIES = {
    "cursor": ("cursor-agent", "agent"),
    "antigravity": ("agy",),
    "claude": ("claude",),
}


def _int(name: str, default: int, minimum: int = 0) -> int:
    try:
        return max(minimum, int(env(name, str(default))))
    except ValueError:
        return default


# A real key is random and long. A short value is a name or a typo (e.g. a Kubernetes Secret name), so refuse it.
MIN_KEY_CHARS = 32


def gateway_key() -> str:
    return env("DEV_AGENT_GATEWAY_KEY")


def backend_order() -> tuple[str, ...]:
    """Enabled backends in the order they are tried (cheapest or least used first)."""
    seen: list[str] = []
    for part in env("DEV_AGENT_GATEWAY_BACKENDS", DEFAULT_BACKENDS).split(","):
        name = part.strip().lower()
        if name in KNOWN_BACKENDS and name not in seen:
            seen.append(name)
    return tuple(seen)


def daily_cap(backend: str) -> int:
    default = _int("DEV_AGENT_GATEWAY_CAP_DEFAULT", 50)
    return _int(f"DEV_AGENT_GATEWAY_CAP_{backend.upper()}", default)


def parallel(backend: str) -> int:
    return _int(f"DEV_AGENT_GATEWAY_PARALLEL_{backend.upper()}", 1, minimum=1)


def queue_sec() -> int:
    return _int("DEV_AGENT_GATEWAY_QUEUE_SEC", 20)


def call_timeout_sec() -> int:
    return _int("DEV_AGENT_GATEWAY_CALL_TIMEOUT_SEC", 120, minimum=5)


def max_prompt_chars() -> int:
    return _int("DEV_AGENT_GATEWAY_MAX_PROMPT_CHARS", 100_000, minimum=1000)


def cooldown_sec(kind: str) -> int:
    """Seconds a backend is skipped after a failure of this kind."""
    defaults = {"cap": 1800, "login": 3600, "timeout": 120, "error": 120, "empty": 120, "bad_json": 0}
    return _int(f"DEV_AGENT_GATEWAY_COOLDOWN_{kind.upper()}_SEC", defaults.get(kind, 120))


def state_file() -> Path | None:
    raw = env("DEV_AGENT_GATEWAY_STATE_FILE")
    return Path(raw).expanduser() if raw else None


def binary_for(backend: str) -> str | None:
    return env(f"DEV_AGENT_GATEWAY_{backend.upper()}_BIN") or which_any(*_BINARIES.get(backend, ()))


def login_source() -> Path | None:
    """The shared CLI-home volume. Set it and the CLIs run in a small HOME holding only the logins."""
    raw = env("DEV_AGENT_GATEWAY_LOGIN_SRC")
    return Path(raw).expanduser() if raw else None


def model_for(backend: str) -> str:
    """Model passed to the CLI as --model; empty means the CLI's own default."""
    return env(f"DEV_AGENT_GATEWAY_{backend.upper()}_MODEL")
