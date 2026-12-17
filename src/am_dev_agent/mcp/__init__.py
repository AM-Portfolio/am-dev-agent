"""Optional FastMCP surface at /mcp (install with pip install -e '.[mcp]')."""

from __future__ import annotations

from typing import Any


def maybe_mount_mcp(app: Any, deps: Any) -> bool:
    """Bind deps and mount /mcp when enabled and the mcp extra is installed."""
    from am_dev_agent.shared.config import mcp_enabled

    if not mcp_enabled():
        return False
    try:
        from am_dev_agent.mcp.base import bind_deps
        from am_dev_agent.mcp.mount import mount_mcp

        import am_dev_agent.mcp.tools  # noqa: F401 — register tools

        bind_deps(deps)
        mount_mcp(app)
        return True
    except ImportError:
        return False


__all__ = ["maybe_mount_mcp"]
