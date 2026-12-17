"""FastMCP server object and AppDeps binding.

Do NOT use `from __future__ import annotations` — FastMCP introspects
parameter annotations with issubclass(), which fails on postponed forms.
"""

from typing import TYPE_CHECKING, Optional

from mcp.server.fastmcp import FastMCP

if TYPE_CHECKING:
    from am_dev_agent.shared.deps import AppDeps

try:
    from mcp.server.transport_security import TransportSecuritySettings

    _security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
except Exception:  # pragma: no cover - older mcp SDKs
    _security = None

_mcp_kwargs = {
    "instructions": (
        "AM Dev Agent — start/list/cancel coding sessions, poll events, "
        "ownership view, answer mid-session asks. Tools go through WorkIntake "
        "(same path as REST / webhook / Temporal). MCP Hub only for coding "
        "CLI tools; no host launchers."
    ),
    "streamable_http_path": "/",
    "stateless_http": True,
}
if _security is not None:
    _mcp_kwargs["transport_security"] = _security

mcp = FastMCP("am-dev-agent", **_mcp_kwargs)

_deps: Optional["AppDeps"] = None


def bind_deps(deps: "AppDeps") -> None:
    global _deps
    _deps = deps


def get_deps() -> "AppDeps":
    if _deps is None:
        raise RuntimeError("am-dev-agent MCP deps not bound — call bind_deps first")
    return _deps
