"""Mount FastMCP at /mcp without slash redirect (Traefik ROOT_PATH safe)."""

from typing import Any


def mount_mcp(app: Any) -> None:
    """Expose Control MCP at /mcp (public URL: {ROOT_PATH}/mcp)."""
    import logging

    from starlette.routing import BaseRoute, Match, NoMatchFound, get_route_path
    from starlette.types import ASGIApp, Receive, Scope, Send

    from am_dev_agent.mcp.base import mcp

    log = logging.getLogger("am_dev_agent.mcp")

    class _McpRoute(BaseRoute):
        def __init__(self, asgi: ASGIApp, *, name: str) -> None:
            self.app = asgi
            self.name = name

        def matches(self, scope: Scope) -> tuple[Match, dict[str, Any]]:
            if scope["type"] not in ("http", "websocket"):
                return Match.NONE, {}
            path = get_route_path(scope)
            if path == "/mcp" or path.startswith("/mcp/"):
                return Match.FULL, {"endpoint": self.app}
            return Match.NONE, {}

        async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
            scope = dict(scope)
            path = get_route_path(scope)
            rest = path[len("/mcp") :] or "/"
            if not rest.startswith("/"):
                rest = "/" + rest
            scope["path"] = rest
            scope["root_path"] = ""
            if "raw_path" in scope:
                scope["raw_path"] = rest.encode("utf-8")
            await self.app(scope, receive, send)

        def url_path_for(self, name: str, /, **path_params: Any) -> Any:
            raise NoMatchFound(name, path_params)

    def _attach(mcp_app: ASGIApp, name: str) -> None:
        app.router.routes.insert(0, _McpRoute(mcp_app, name=name))

    try:
        mcp_app = mcp.streamable_http_app()
        app.state.mcp_session_manager = mcp.session_manager
        _attach(mcp_app, "dev_agent_mcp")
        log.info(
            "Dev-agent MCP at /mcp (path=%s, stateless=%s)",
            getattr(mcp.settings, "streamable_http_path", "?"),
            getattr(mcp.settings, "stateless_http", "?"),
        )
        return
    except Exception as exc:
        log.warning("streamable MCP mount failed: %s", exc)
    try:
        mcp_app = mcp.sse_app()  # type: ignore[attr-defined]
        _attach(mcp_app, "dev_agent_mcp_sse")
        log.info("Dev-agent MCP at /mcp (SSE fallback)")
    except Exception as exc:
        log.exception("Dev-agent MCP failed to mount: %s", exc)
