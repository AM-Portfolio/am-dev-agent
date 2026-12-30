"""Small HTTP clients for the dev-agent API and Langfuse. Keys come from the environment."""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import requests

DATASET = "dev-agent-cases"


class DailyLimit(Exception):
    pass


class DevAgent:
    """Runs inside the cluster: sessions go through the API's `/mcp` route, as the MCP hub's do."""

    def __init__(self) -> None:
        self.root = os.environ["DEV_AGENT_URL"].rstrip("/")

    def health(self) -> dict[str, Any]:
        reply = requests.get(f"{self.root}/api/v1/dev-agent/health", timeout=60)
        reply.raise_for_status()
        return reply.json()

    def _tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        out = self._parse(*asyncio.run(_call_tool(f"{self.root}/mcp/", name, args)))
        if not out.get("ok"):
            raise RuntimeError(f"{name}: {out.get('error')}")
        return out

    @staticmethod
    def _parse(failed: bool, text: str) -> dict[str, Any]:
        if failed:
            raise (DailyLimit if "daily feature limit" in text else RuntimeError)(text)
        out = json.loads(text)
        if not out.get("ok", True) and "daily feature limit" in str(out.get("error")):
            raise DailyLimit(text)
        return out

    def start(self, body: dict[str, Any]) -> str:
        names = {"baseSha": "base_sha", "noPush": "no_push"}
        args = {names.get(key, key): value for key, value in body.items()}
        return self._tool("dev_agent_start_session", {**args, "requester": "service:evals"})["sessionId"]

    def get(self, session_id: str) -> dict[str, Any]:
        return self._tool("dev_agent_get_session", {"session_id": session_id})["item"]


async def _call_tool(url: str, name: str, args: dict[str, Any]) -> tuple[bool, str]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    async with streamablehttp_client(url) as (read, write, _), ClientSession(read, write) as session:
        await session.initialize()
        result = await session.call_tool(name, args)
        return bool(result.isError), "".join(getattr(c, "text", "") for c in result.content)


class Langfuse:
    def __init__(self) -> None:
        self.url = os.environ["LANGFUSE_HOST"].rstrip("/") + "/api/public"
        self.auth = (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"])

    def _call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        reply = requests.request(method, self.url + path, auth=self.auth, timeout=30, **kw)
        reply.raise_for_status()
        return reply.json()

    def create_dataset(self, name: str) -> None:
        self._call("POST", "/v2/datasets", json={"name": name})

    def upsert_item(self, item_id: str, body: dict[str, Any]) -> None:
        self._call("POST", "/dataset-items", json={"id": item_id, **body})

    def link(self, run_name: str, item_id: str, trace_id: str) -> None:
        self._call("POST", "/dataset-run-items",
                   json={"runName": run_name, "datasetItemId": item_id, "traceId": trace_id})

    def score(self, trace_id: str, name: str, value: float, comment: str = "") -> None:
        # The id makes a second run of the same check replace the score, not add one.
        self._call("POST", "/scores", json={"id": f"{trace_id}-{name}", "traceId": trace_id,
                                            "name": name, "value": value, "comment": comment})

    def trace(self, trace_id: str) -> dict[str, Any]:
        data = self._call("GET", f"/traces/{trace_id}")
        return {**data, "scores": {s["name"]: s["value"] for s in data.get("scores") or []}}

    def trace_for(self, session: dict[str, Any]) -> dict[str, Any] | None:
        found = self._call("GET", "/traces",
                           params={"sessionId": session.get("workId") or session["id"], "limit": 50})
        mine = [t for t in found.get("data") or []
                if (t.get("metadata") or {}).get("devAgentSession") == session["id"]]
        return self.trace(max(mine, key=lambda t: t["timestamp"])["id"]) if mine else None

    def run_scores(self, run_name: str) -> dict[str, dict[str, float]]:
        run = self._call("GET", f"/datasets/{DATASET}/runs/{run_name}")
        return {item["datasetItemId"].removeprefix("dev-agent-"): self.trace(item["traceId"])["scores"]
                for item in run.get("datasetRunItems") or []}
