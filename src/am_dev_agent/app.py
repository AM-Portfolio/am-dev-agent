"""am-dev-agent composition root."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from am_dev_agent.adapters.coding import default_registry
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.dispatch.remote_config import check_remote_config
from am_dev_agent.adapters.intake.service import WorkIntake
from am_dev_agent.adapters.merge.manager import MergeManager, build_pr_opener
from am_dev_agent.adapters.usage_store.factory import build_usage_store
from am_dev_agent.features import (
    backends,
    controls,
    coordination,
    health,
    llm_gateway,
    merge,
    metrics,
    ownership,
    sessions,
    usage,
    webhooks,
    work,
)
from am_dev_agent.shared.config import (
    coding_dry_run,
    execution_mode,
    host,
    temporal_enabled,
    workspace_root,
)
from am_dev_agent.shared.deps import AppDeps
from am_dev_agent.shared.dotenv_load import load_dotenv_once
from am_dev_agent.shared.logging_setup import configure_logging, get_logger

load_dotenv_once()
configure_logging("app")
log = get_logger("app")


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Runs the remote-mode dispatch thread and MCP session manager for the server life."""
    thread = getattr(app.state, "dispatch_thread", None)
    mcp_mgr = getattr(app.state, "mcp_session_manager", None)
    async with AsyncExitStack() as stack:
        if mcp_mgr is not None:
            await stack.enter_async_context(mcp_mgr.run())
        if thread is not None:
            thread.start()
        try:
            yield
        finally:
            if thread is not None:
                thread.stop()


def create_app(
    *,
    coding: CodingBackendRegistry | None = None,
    merge_mgr: MergeManager | None = None,
    intake: WorkIntake | None = None,
) -> FastAPI:
    check_remote_config()  # remote mode with local-only state must not start at all
    app = FastAPI(title="AM Dev Agent", version="0.2.0", lifespan=_lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=os.environ.get(
            "DEV_AGENT_CORS_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173",
        ).split(","),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    registry = coding or default_registry()
    if merge_mgr is None:
        temporal = registry.temporal

        def _on_rebase(merged, peer) -> None:
            temporal.signal_base_advanced(peer.id, from_session=merged.id)

        merge_mgr = MergeManager(
            store=registry.store,
            tracker=registry.tracker,
            worktrees=registry.worktrees,
            pr_opener=build_pr_opener(),
            lease=registry.lease,
            on_peer_rebase_required=_on_rebase,
            work_store=registry.work_store,
        )

    work_intake = intake or WorkIntake(coding=registry)
    deps = AppDeps(coding=registry, merge=merge_mgr, intake=work_intake)
    try:
        registry.recover_orphans()  # running sessions with no live process -> paused
    except Exception:  # noqa: BLE001 - never block startup
        pass
    app.state.deps = deps
    app.state.usage = build_usage_store()
    app.state.dispatch_thread = None
    if execution_mode() == "remote":
        from am_dev_agent.features.coordination.dispatch_thread import build_dispatch_thread

        dispatch_thread = build_dispatch_thread(registry)
        app.state.dispatch_thread = dispatch_thread  # started/stopped by _lifespan
    for feature in (
        health,
        llm_gateway,
        backends,
        controls,
        sessions,
        coordination,
        merge,
        ownership,
        webhooks,
        work,
        metrics,
        usage,
    ):
        app.include_router(feature.router)
    from am_dev_agent.mcp import maybe_mount_mcp

    maybe_mount_mcp(app, deps)
    log.info(
        "app ready dry_run=%s execution=%s temporal=%s workspace=%s",
        coding_dry_run(),
        execution_mode(),
        temporal_enabled(),
        workspace_root(),
    )
    return app


app = create_app()


def main() -> None:
    import uvicorn

    h, p = host()
    log.info("starting uvicorn host=%s port=%s", h, p)
    uvicorn.run("am_dev_agent.app:app", host=h, port=p, reload=False)


if __name__ == "__main__":
    main()
