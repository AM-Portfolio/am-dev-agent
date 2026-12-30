"""OpenAI-shaped endpoints so LiteLLM (or any client) can use the subscription CLIs as one model route.

Mounted under /v1/llm and NOT exposed by the ingress (cluster-internal only). Auth: bearer gateway key.
"""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, ConfigDict

from am_dev_agent.features.llm_gateway import settings
from am_dev_agent.features.llm_gateway.service import GatewayError, GatewayService

router = APIRouter(prefix="/v1/llm", tags=["llm-gateway"])


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")  # temperature, max_tokens etc. are accepted and ignored
    model: str
    messages: list[dict[str, Any]]
    response_format: dict[str, Any] | None = None
    stream: bool = False


def _service(request: Request) -> GatewayService:
    svc = getattr(request.app.state, "llm_gateway", None)
    if svc is None:
        svc = request.app.state.llm_gateway = GatewayService()
    return svc


def require_key(authorization: str | None = Header(default=None)) -> None:
    expected = settings.gateway_key()
    if not expected:  # fail closed: no key configured means nobody gets in
        raise HTTPException(status_code=503, detail="gateway key not configured")
    if len(expected) < settings.MIN_KEY_CHARS:  # guessable value: refuse everyone rather than accept it
        raise HTTPException(status_code=503, detail="gateway key too weak (need 32+ random characters)")
    supplied = (authorization or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="invalid gateway key")


def _error(exc: GatewayError) -> JSONResponse:
    headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else {}
    return JSONResponse(
        status_code=exc.status,
        content={"error": {"message": exc.detail, "type": "gateway_error", "code": exc.status}},
        headers=headers,
    )


@router.post("/chat/completions", dependencies=[Depends(require_key)])
def chat_completions(body: ChatRequest, request: Request):
    if body.stream:
        return _error(GatewayError(400, "streaming is not supported"))
    json_mode = (body.response_format or {}).get("type") in {"json_object", "json_schema"}
    try:
        return _service(request).complete(body.model, body.messages, json_mode=json_mode)
    except GatewayError as exc:
        return _error(exc)


@router.get("/models", dependencies=[Depends(require_key)])
def models(request: Request) -> dict[str, Any]:
    data = [{"id": m, "object": "model", "owned_by": "am-dev-agent"} for m in _service(request).models()]
    return {"object": "list", "data": data}


@router.get("/health", dependencies=[Depends(require_key)])
def health(request: Request) -> dict[str, Any]:
    return _service(request).health()


@router.get("/metrics", dependencies=[Depends(require_key)], response_class=PlainTextResponse)
def metrics(request: Request) -> str:
    return _service(request).state.metrics_text()
