"""In-memory Vault KV-v2 fetch for `am-dev-agent` MCP Hub token (zero disk persistence)."""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
from typing import Optional

log = logging.getLogger(__name__)

_CACHE_TTL_S = 300
_cached: tuple[float, str, str] | None = None  # (expires_at, vpath, token)


def clear_cache() -> None:
    global _cached
    _cached = None


def _resolve_env(explicit: Optional[str] = None) -> str:
    raw = (
        explicit
        or os.environ.get("DEV_AGENT_ENV")
        or os.environ.get("AM_ENV")
        or os.environ.get("APP_ENV")
        or "dev"
    )
    norm = raw.strip().lower()
    if norm in ("production", "prd"):
        return "prod"
    if norm in ("dev", "preprod", "prod"):
        return norm
    return "dev"


def fetch_vault_mcp_token(env: Optional[str] = None) -> Optional[str]:
    """Fetch `amt_*` token from Vault KV-v2 in memory; fail closed on errors."""
    global _cached
    vtok = (os.environ.get("VAULT_TOKEN") or "").strip()
    if not vtok:
        return None
    target_env = _resolve_env(env)
    vpath = (
        os.environ.get("DEV_AGENT_VAULT_MCP_TOKEN_PATH")
        or f"apps/data/{target_env}/agents/mcp-token"
    ).strip().lstrip("/")
    now = time.monotonic()
    if _cached and _cached[0] > now and _cached[1] == vpath:
        return _cached[2]

    vaddr = (os.environ.get("VAULT_ADDR") or "https://vault.asrax.in").strip().rstrip("/")
    req = urllib.request.Request(
        f"{vaddr}/v1/{vpath}",
        headers={
            "X-Vault-Token": vtok,
            "Accept": "application/json",
            "User-Agent": "am-dev-agent/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        log.warning("Vault MCP token fetch failed path=%s status=%s", vpath, exc.code)
        return None
    except Exception as exc:  # noqa: BLE001
        log.warning("Vault MCP token fetch error path=%s err=%s", vpath, type(exc).__name__)
        return None

    data = payload.get("data") or {}
    inner = data.get("data") if isinstance(data.get("data"), dict) else data
    tok = (inner.get("token") or "") if isinstance(inner, dict) else ""
    if not isinstance(tok, str) or not tok.strip().startswith("amt_"):
        log.warning("Vault MCP token missing or invalid format at path=%s", vpath)
        return None
    clean = tok.strip()
    _cached = (now + _CACHE_TTL_S, vpath, clean)
    return clean

