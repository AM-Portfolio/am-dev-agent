"""am-dev-agent composition root."""

from __future__ import annotations

import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from am_dev_agent.adapters.coding import default_registry
from am_dev_agent.adapters.coding.registry import CodingBackendRegistry
from am_dev_agent.adapters.intake.service import WorkIntake
from am_dev_agent.adapters.merge.manager import MergeManager, StubPrOpener
from am_dev_agent.features import (
    backends,
    coordination,
    health,
    llm_gateway,
    merge,
    ownership,
    sessions,
    webhooks,
)
from am_dev_agent.shared.config import (
    coding_dry_run,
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


def create_app(
    *,
    coding: CodingBackendRegistry | None = None,
    merge_mgr: MergeManager | None = None,
    intake: WorkIntake | None = None,
) -> FastAPI:
    app = FastAPI(title="AM Dev Agent", version="0.2.0")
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
            pr_opener=StubPrOpener(),
            lease=registry.lease,
            on_peer_rebase_required=_on_rebase,
        )

    work_intake = intake or WorkIntake(coding=registry)
    deps = AppDeps(coding=registry, merge=merge_mgr, intake=work_intake)
    try:
        registry.recover_orphans()  # running sessions with no live process -> paused
    except Exception:  # noqa: BLE001 - never block startup
        pass
    app.state.deps = deps
    for feature in (
        health,
        llm_gateway,
        backends,
        sessions,
        coordination,
        merge,
        ownership,
        webhooks,
    ):
        app.include_router(feature.router)
    from am_dev_agent.mcp import maybe_mount_mcp

    maybe_mount_mcp(app, deps)
    log.info(
        "app ready dry_run=%s temporal=%s workspace=%s",
        coding_dry_run(),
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
