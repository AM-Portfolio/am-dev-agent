"""Gateway-only app for the CLI pod: no git, Temporal or session code, so it starts fast and stays small.

    uvicorn am_dev_agent.features.llm_gateway.standalone:app --host 0.0.0.0 --port 8095
"""

from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI

from am_dev_agent.features.llm_gateway import router, settings
from am_dev_agent.features.llm_gateway.service import GatewayService
from am_dev_agent.shared.logging_setup import configure_logging, get_logger

log = get_logger("llm_gateway")


def run_selftest(service: GatewayService) -> dict[str, str]:
    """Ask each enabled CLI one tiny question and log who is signed in. Never logs the answer."""
    results: dict[str, str] = {}
    for backend in settings.backend_order():
        status, note = service.probe(backend)
        results[backend] = status
        log.info("selftest %s: %s %s", backend, status, note)
    question = os.getenv("DEV_AGENT_GATEWAY_SELFTEST_PROMPT", "").strip()
    if question:  # one real chat completion through the same path the HTTP endpoint uses
        try:
            reply = service.complete("cli-auto", [{"role": "user", "content": question}])
            text = reply["choices"][0]["message"]["content"]
            log.info("selftest chat via %s: %s", reply["x_gateway"]["backend"], text[:400].replace("\n", " "))
            results["chat"] = "ok"
        except Exception as exc:  # report, never crash start-up
            log.info("selftest chat: failed %s", exc)
            results["chat"] = "failed"
    return results


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging("app")  # this slim app has no other logging setup, so INFO lines would be dropped
    app.state.llm_gateway = GatewayService()
    # Opt-in (DEV_AGENT_GATEWAY_SELFTEST=1): each probe uses one call from that CLI's daily cap.
    if os.getenv("DEV_AGENT_GATEWAY_SELFTEST", "").lower() in ("1", "true", "yes"):
        threading.Thread(target=run_selftest, args=(app.state.llm_gateway,), daemon=True).start()
    yield


app = FastAPI(title="AM LLM Gateway", version="0.1.0", lifespan=lifespan)
app.include_router(router)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Process is up. CLI login state is reported by the key-protected /v1/llm/health."""
    return {"status": "ok"}
