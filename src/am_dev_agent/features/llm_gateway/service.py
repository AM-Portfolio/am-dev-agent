"""Pick a CLI backend, run one question, fall through to the next on cap, login, timeout or bad output.

Level 1 of the fallback chain. Level 2 is LiteLLM: when this raises 429/503/502 it moves the same
request to the paid route.
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from am_dev_agent.adapters.coding.limits import detect_limit
from am_dev_agent.features.llm_gateway import settings
from am_dev_agent.features.llm_gateway.commands import build_call
from am_dev_agent.features.llm_gateway.jsonfix import extract_json_object
from am_dev_agent.features.llm_gateway.lean_home import LeanHome
from am_dev_agent.features.llm_gateway.runner import Runner, subprocess_runner
from am_dev_agent.features.llm_gateway.state import GatewayState
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("llm_gateway")

AUTO_MODEL = "cli-auto"
_LOGIN_RE = re.compile(
    r"(not logged in|please (?:log ?in|sign ?in)|login required|authentication (?:required|failed)"
    r"|unauthori[sz]ed|/login|not authenticated|invalid api key|no api key)",
    re.IGNORECASE,
)
_JSON_NUDGE = "\n\nReply with a single JSON object only. No other text, no code fence."
# A CLI can print its limit notice and still exit 0; only trust that for short answers.
_SHORT_LIMIT_NOTICE_CHARS = 400


class GatewayError(Exception):
    def __init__(self, status: int, detail: str, retry_after: int | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.retry_after = retry_after


class _Failed(Exception):
    def __init__(self, kind: str, note: str) -> None:
        super().__init__(note)
        self.kind = kind
        self.note = note


def flatten_messages(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            texts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    texts.append(str(part.get("text", "")))
                else:
                    raise GatewayError(400, "only text content is supported (no images)")
            content = "\n".join(texts)
        parts.append(f"{str(m.get('role', 'user')).upper()}:\n{content or ''}")
    return "\n\n".join(parts)


class GatewayService:
    def __init__(
        self,
        *,
        runner: Runner = subprocess_runner,
        state: GatewayState | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._run_cli = runner
        self._clock = clock
        self.state = state or GatewayState(clock=clock, path=settings.state_file())
        self._slots: dict[str, threading.BoundedSemaphore] = {}
        self._slot_lock = threading.Lock()
        self._cwd = tempfile.mkdtemp(prefix="llm-gateway-")  # empty folder: the CLI sees no repo
        source = settings.login_source()
        self._lean = LeanHome(source, Path(tempfile.mkdtemp(prefix="llm-gateway-home-"))) if source else None

    def models(self) -> list[str]:
        return [AUTO_MODEL] + [f"cli-{b}" for b in settings.backend_order()]

    def _slot(self, backend: str) -> threading.BoundedSemaphore:
        with self._slot_lock:
            if backend not in self._slots:
                self._slots[backend] = threading.BoundedSemaphore(settings.parallel(backend))
            return self._slots[backend]

    def _candidates(self, model: str) -> list[str]:
        order = settings.backend_order()
        if model in (AUTO_MODEL, "auto"):
            return list(order)
        name = model.removeprefix("cli-")
        if name not in settings.KNOWN_BACKENDS:
            raise GatewayError(404, f"unknown model {model!r}")
        if name not in order:
            raise GatewayError(400, f"backend {name!r} is disabled")
        return [name]

    def _child_env(self) -> dict[str, str]:
        env = dict(os.environ)
        for secret in ("DEV_AGENT_GATEWAY_KEY", "AM_MCP_HUB_TOKEN", "DEV_AGENT_JWT_SECRET"):
            env.pop(secret, None)
        if self._lean:  # logins only: no skills, rules or MCP servers to load on every start
            env["HOME"] = str(self._lean.home)
            env.pop("XDG_CONFIG_HOME", None)
        return env

    def _ask(self, backend: str, binary: str, prompt: str) -> str:
        call = build_call(backend, binary, prompt, settings.model_for(backend))
        if self._lean:
            self._lean.sync_in(backend)
        started = time.monotonic()
        try:
            res = self._run_cli(call, timeout=settings.call_timeout_sec(), env=self._child_env(), cwd=self._cwd)
        finally:
            if self._lean:
                self._lean.sync_back(backend)
        log.info("cli call backend=%s secs=%.1f", backend, time.monotonic() - started)
        tail = [ln for ln in (res.stderr + "\n" + res.stdout).splitlines() if ln.strip()]
        if res.timed_out:
            raise _Failed("timeout", f"no answer in {settings.call_timeout_sec()}s")
        if res.returncode != 0:
            limit = detect_limit(tail)
            if limit:
                raise _Failed("cap", limit)
            if _LOGIN_RE.search("\n".join(tail[-25:])):
                raise _Failed("login", "login needed")
            raise _Failed("error", f"exit {res.returncode}: {(tail[-1] if tail else '')[:1200]}")
        text = res.stdout.strip()
        if not text:
            raise _Failed("empty", "empty answer")
        if len(text) < _SHORT_LIMIT_NOTICE_CHARS:
            limit = detect_limit(text.splitlines())
            if limit:
                raise _Failed("cap", limit)
        return text

    def _answer(self, backend: str, binary: str, prompt: str, json_mode: bool) -> str:
        self.state.count_call(backend)
        text = self._ask(backend, binary, prompt)
        if not json_mode:
            return text
        found = extract_json_object(text)
        if found is None:  # one retry that asks for JSON only
            self.state.count_call(backend)
            found = extract_json_object(self._ask(backend, binary, prompt + _JSON_NUDGE))
        if found is None:
            raise _Failed("bad_json", "answer was not a JSON object")
        return found

    def complete(self, model: str, messages: list[dict[str, Any]], *, json_mode: bool = False) -> dict[str, Any]:
        candidates = self._candidates(model)
        prompt = flatten_messages(messages)
        if len(prompt) > settings.max_prompt_chars():
            raise GatewayError(413, f"prompt too long ({len(prompt)} > {settings.max_prompt_chars()} chars)")

        notes: dict[str, str] = {}
        retry_after: list[int] = []
        capped_or_busy = False
        for backend in candidates:
            usable, why, wait = self.state.available(backend)
            if not usable:
                notes[backend] = why
                retry_after.append(wait)
                capped_or_busy = True
                self.state.metric(backend, "skipped")
                continue
            binary = settings.binary_for(backend)
            if not binary:
                notes[backend] = "binary not installed"
                self.state.metric(backend, "missing")
                continue
            slot = self._slot(backend)
            if not slot.acquire(timeout=settings.queue_sec()):
                notes[backend] = "busy"
                retry_after.append(5)
                capped_or_busy = True
                self.state.metric(backend, "busy")
                continue
            try:
                text = self._answer(backend, binary, prompt, json_mode)
            except _Failed as exc:
                notes[backend] = f"{exc.kind}: {exc.note}"
                self.state.cool(backend, exc.kind)
                self.state.metric(backend, exc.kind)
                capped_or_busy = capped_or_busy or exc.kind == "cap"
                retry_after.append(settings.cooldown_sec(exc.kind) or 5)
                log.warning("backend %s failed kind=%s note=%s", backend, exc.kind, exc.note)
                continue
            finally:
                slot.release()
            self.state.metric(backend, "ok")
            if notes:
                self.state.metric(backend, "served_after_fallback")
            return self._response(model, backend, prompt, text, notes)

        detail = "; ".join(f"{b}: {n}" for b, n in notes.items()) or "no backend enabled"
        wait = min(retry_after) if retry_after else None
        if capped_or_busy:
            raise GatewayError(429, detail, wait)
        if all(n.startswith(("login", "binary")) for n in notes.values()) and notes:
            raise GatewayError(503, detail, wait)
        raise GatewayError(502, detail, wait)

    def _response(self, model: str, backend: str, prompt: str, text: str, skipped: dict[str, str]) -> dict[str, Any]:
        p, c = len(prompt) // 4, len(text) // 4
        return {
            "id": f"chatcmpl-gw-{uuid.uuid4().hex[:16]}",
            "object": "chat.completion",
            "created": int(self._clock()),
            "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": p, "completion_tokens": c, "total_tokens": p + c},
            "x_gateway": {"backend": backend, "estimated_usage": True, "skipped": skipped},
        }

    def probe(self, backend: str) -> tuple[str, str]:
        """One tiny real question to one CLI. Returns (status, note): ok, no-binary, or the failure kind."""
        binary = settings.binary_for(backend)
        if not binary:
            return "no-binary", "CLI not found in this image"
        self.state.count_call(backend)
        try:
            self._ask(backend, binary, "Reply with the single word OK.")
        except _Failed as exc:
            return exc.kind, exc.note
        return "ok", ""

    def health(self) -> dict[str, Any]:
        order = settings.backend_order()
        snap = self.state.snapshot(order)
        for b in order:
            snap[b]["binary"] = bool(settings.binary_for(b))
        return {"backends": snap, "order": list(order)}
