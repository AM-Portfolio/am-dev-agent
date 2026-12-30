"""Local coding CLI spawn + append-only NDJSON event log."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from am_dev_agent.adapters.coding import tracing
from am_dev_agent.adapters.coding.skill_gate import write_settings
from am_dev_agent.adapters.session_policy.required_skills import (
    disarming_settings,
    gate_enabled,
    not_installed,
    required_for,
    unproven_allowed,
)
from am_dev_agent.adapters.coding.prompt import build_prompt
from am_dev_agent.adapters.coding.stream_detail import (
    diff_stats,
    head_sha,
    merge_stats,
    loaded_by,
    parse_skill_uses,
    parse_work_summary,
)
from am_dev_agent.adapters.workflow.evidence import parse_todos
from am_dev_agent.adapters.coding.ask_bridge import parse_ask_payload
from am_dev_agent.adapters.coding.base import CodingSession, which_any
from am_dev_agent.adapters.coding.limits import detect_limit
from am_dev_agent.adapters.coding.proc_group import popen_group_kwargs
from am_dev_agent.adapters.coding.run_facts import add_facts, result_facts
from am_dev_agent.adapters.coding.vault_mcp_token import fetch_vault_mcp_token
from am_dev_agent.adapters.event_log import EventLogPort, build_event_log
from am_dev_agent.adapters.event_log.factory import build_live_events
from am_dev_agent.adapters.event_log.live import LiveEvents
from am_dev_agent.adapters.session_policy import output_contract
from am_dev_agent.shared.config import cache_dir, file_log_enabled, hub_sse_url
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("coding.runtime")


def compose_prompt(session: CodingSession, resume_prompt: str | None) -> str:
    """The text a first spawn hands to the coding CLI (before gate lines are added).

    Same rule as `spawn`: only Claude Code gets the skill routing, work rules and
    output contract in its prompt; the other CLIs get the task and read the seed
    from the environment. A resume brief is sent as is.
    """
    if resume_prompt:
        return resume_prompt
    if session.backend == "claude-code":
        return build_prompt(session, session.task)
    return session.task


def session_events_path(session_id: str) -> Path:
    return cache_dir() / "sessions" / session_id / "events.ndjson"


_event_log: EventLogPort | None = None
_live_events: LiveEvents | None = None
_event_log_lock = threading.Lock()


def configure_event_log(log: EventLogPort | None, live: LiveEvents | None = None) -> None:
    """Install the event log (tests, worker); None resets to the lazy default."""
    global _event_log, _live_events
    with _event_log_lock:
        _event_log = log
        _live_events = live


def _ensure_default() -> None:
    global _event_log, _live_events
    if _live_events is None:
        _live_events = build_live_events()
    if _event_log is None:
        _event_log = build_event_log(_live_events)


def _default_log() -> EventLogPort:
    with _event_log_lock:
        _ensure_default()
        return _event_log  # type: ignore[return-value]


def get_live_events() -> LiveEvents:
    """The wakeup channel matching the default event log."""
    with _event_log_lock:
        _ensure_default()
        return _live_events  # type: ignore[return-value]


def append_event(session_id: str, event: dict[str, Any]) -> None:
    _default_log().append(session_id, event)


def read_events(session_id: str, *, after: int = 0) -> list[dict[str, Any]]:
    return _default_log().read(session_id, after=after)


def event_count(session_id: str) -> int:
    return _default_log().count(session_id)


_SPAWNABLE = frozenset({"claude-code", "codex", "antigravity", "cursor"})
_MIRROR_MAX = 400


def _clip(text: str, limit: int = _MIRROR_MAX) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _stream_json_enabled() -> bool:
    """On so skills and tools are seen; DEV_AGENT_CLAUDE_STREAM_JSON=0 opts out."""
    flag = os.environ.get("DEV_AGENT_CLAUDE_STREAM_JSON", "1").strip().lower()
    return flag not in {"0", "false", "no", "off"}


def parse_stream_json_line(line: str) -> tuple[list[str], list[str]] | None:
    """Parse one Claude stream-json line into (text_lines, tool_names).

    Returns None when the line is not a JSON object, so callers treat it as plain text.
    """
    try:
        obj = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(obj, dict):
        return None
    texts: list[str] = []
    tools: list[str] = []
    if obj.get("type") == "assistant":
        content = (obj.get("message") or {}).get("content") or []
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and block.get("text"):
                texts.extend(str(block["text"]).splitlines())
            elif block.get("type") == "tool_use" and block.get("name"):
                tools.append(str(block["name"]))
    elif obj.get("type") == "result" and obj.get("is_error"):
        texts.append(f"error: {obj.get('result', '')}")
    return texts, tools


def stream_json_session_id(line: str) -> str | None:
    """Claude stream-json events carry the CLI session id (used for native --resume)."""
    try:
        obj = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return None
    sid = obj.get("session_id") if isinstance(obj, dict) else None
    return str(sid) if sid else None


def _skip_permissions(cli: str) -> bool:
    """On unless DEV_AGENT_<CLI>_SKIP_PERMISSIONS turns it off."""
    flag = os.environ.get(f"DEV_AGENT_{cli}_SKIP_PERMISSIONS", "1").strip().lower()
    return flag not in {"0", "false", "no", "off"}


@dataclass
class SpawnHandle:
    session_id: str
    pid: int | None = None
    process: subprocess.Popen[str] | None = None
    thread: threading.Thread | None = None
    exit_code: int | None = None
    awaiting_result: bool = False  # stream-json run whose cost is not read yet


@dataclass
class CodingRuntime:
    """Spawns Claude/Codex/Antigravity/Cursor in the session worktree when dry-run is off."""

    _handles: dict[str, SpawnHandle] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    on_ask: Any = None  # Callable[[session_id, ask_dict], None]
    on_exit: Any = None  # Callable[[session], None], called after every spawn exit
    # Worker only (defaults keep in-process behavior): own process group for the CLI,
    # and a filter that removes worker credentials from the CLI environment.
    new_process_group: bool = False
    env_filter: Any = None  # Callable[[dict[str, str]], dict[str, str]]

    def is_alive(self, session_id: str) -> bool:
        with self._lock:
            handle = self._handles.get(session_id)
        return bool(handle and handle.process and handle.process.poll() is None)

    def binary_for(self, backend: str) -> str | None:
        if backend == "claude-code":
            return os.environ.get("DEV_AGENT_CLAUDE_BIN", "").strip() or which_any(
                "claude"
            )
        if backend == "codex":
            return os.environ.get("DEV_AGENT_CODEX_BIN", "").strip() or which_any(
                "codex"
            )
        if backend == "antigravity":
            return os.environ.get("DEV_AGENT_ANTIGRAVITY_BIN", "").strip() or which_any(
                "agy", "gemini", "antigravity"
            )
        if backend == "cursor":
            return os.environ.get("DEV_AGENT_CURSOR_BIN", "").strip() or which_any(
                "cursor-agent"
            )
        return None

    def can_spawn(self, backend: str) -> bool:
        return backend in _SPAWNABLE and bool(self.binary_for(backend))

    def spawn(
        self,
        session: CodingSession,
        *,
        prompt: str | None = None,
        resume_id: str | None = None,
    ) -> SpawnHandle | None:
        """Start the CLI. `prompt` replaces the task (resume brief); `resume_id` is the
        vendor session id for Claude's native --resume."""
        task = prompt or session.task
        required = (
            required_for(session.session_policy.phase, session.task) if gate_enabled() else []
        )
        unproven: list[str] = []
        if required and session.backend != "claude-code":
            if unproven_allowed(session.session_policy.phase):
                unproven, required = required, []
                session.used_skills = None  # no proof is expected from this CLI
            else:
                return self._refuse(
                    session, f"{session.backend} cannot be gated; this stage needs {', '.join(required)}"
                )
        # Only Claude Code: the other launchers cannot take a multi-line prompt on Windows.
        if session.backend == "claude-code" and not resume_id:  # a native resume has the brief
            task = build_prompt(session, task)
        if session.backend not in _SPAWNABLE:
            log.info(
                "spawn skipped session_id=%s backend=%s reason=backend_not_spawnable",
                session.id,
                session.backend,
            )
            append_event(
                session.id,
                {
                    "type": "spawn_skipped",
                    "reason": "backend_not_spawnable",
                    "backend": session.backend,
                },
            )
            return None
        binary = self.binary_for(session.backend)
        if not binary:
            log.warning(
                "spawn failed session_id=%s backend=%s reason=binary_missing",
                session.id,
                session.backend,
            )
            append_event(
                session.id,
                {"type": "spawn_failed", "reason": "binary_missing", "backend": session.backend},
            )
            if required:
                session.used_skills, session.loaded_skills = [], []  # nothing proven
            session.status = "unavailable"
            session.error = "backend_unavailable"
            return None

        cwd = session.worktree_path or os.getcwd()
        env = os.environ.copy()
        if hub_sse_url():  # prod has no Hub: do not hand the CLI a URL
            env["AM_MCP_HUB_SSE"] = hub_sse_url()
            mcp_tok = fetch_vault_mcp_token()
            if mcp_tok:
                env["AM_MCP_HUB_TOKEN"] = mcp_tok
            else:
                env.pop("AM_MCP_HUB_TOKEN", None)
        else:
            env.pop("AM_MCP_HUB_SSE", None)
            env.pop("AM_MCP_HUB_TOKEN", None)
        env["DEV_AGENT_SESSION_ID"] = session.id
        if session.context_seed:
            env["DEV_AGENT_CONTEXT_SEED"] = session.context_seed[:12000]
        if self.env_filter is not None:
            env = self.env_filter(env)
        env = tracing.without_keys(env)

        if required:
            problem = self._gate_problem(required, env, cwd)
            if problem:
                return self._refuse(session, problem)
            session.used_skills = session.used_skills or []  # proof is now expected
            if not resume_id:
                task = (
                    f"Before anything else, load with the Skill tool: {', '.join(required)}. "
                    f"Other tools are blocked until then.\n\n{task}"
                )

        if unproven:
            names = ", ".join(unproven)
            task = f"Before anything else, read and follow these installed skills: {names}.\n\n{task}"
            session.logs.append(f"skills not proven: {names}")
            append_event(session.id, {"type": "skills_not_proven", "skills": unproven})

        stream_json = False
        stdin_prompt: str | None = None
        # Non-interactive: Claude/Gemini need -p or they open a TTY session.
        if session.backend == "claude-code":
            stream_json = bool(required) or _stream_json_enabled()  # proof needs it
            if stream_json:
                # stream-json under -p requires --verbose
                cmd = [binary, "-p", "--output-format", "stream-json", "--verbose"]
            else:
                cmd = [binary, "-p", "--output-format", "text"]
            # Headless -p cannot answer permission prompts; skip unless opted out.
            skip = os.environ.get(
                "DEV_AGENT_CLAUDE_SKIP_PERMISSIONS", "1"
            ).strip().lower()
            if skip not in {"0", "false", "no", "off"}:
                cmd.append("--dangerously-skip-permissions")
            if required:
                cmd += ["--settings", write_settings(session.id, required)]
            if resume_id:
                cmd += ["--resume", resume_id]
            if binary.lower().endswith((".cmd", ".bat")):
                # A Windows batch launcher cuts an argument at its first newline.
                stdin_prompt = task
            else:
                cmd.append(task)
        elif session.backend == "antigravity":
            if Path(binary).stem.lower() == "agy":
                # Antigravity's own CLI: -p takes the prompt; headless cannot approve tools.
                # --no-server: a run must not attach to a server recorded on the shared volume
                cmd = [binary, "--output-format", "text", "--no-server"]
                skip = os.environ.get(
                    "DEV_AGENT_ANTIGRAVITY_SKIP_PERMISSIONS", "1"
                ).strip().lower()
                if skip not in {"0", "false", "no", "off"}:
                    cmd.append("--dangerously-skip-permissions")
                cmd += ["-p", task]
            else:
                # gemini CLI; --skip-trust for headless worktrees
                cmd = [binary, "-p", task, "-o", "text", "--skip-trust"]
                if _skip_permissions("ANTIGRAVITY"):  # headless cannot answer prompts
                    cmd += ["--approval-mode", "yolo"]
        elif session.backend == "codex":
            cmd = [binary, "exec", "--skip-git-repo-check"]
            if _skip_permissions("CODEX"):  # the worker pod is the sandbox
                cmd.append("--dangerously-bypass-approvals-and-sandbox")
            cmd.append(task)
        elif session.backend == "cursor":
            cmd = [binary, "-p", "--trust", "--output-format", "text"]
            if _skip_permissions("CURSOR"):
                cmd.append("--force")
            cmd.append(task)
        else:
            cmd = [binary, task]
        started_at = time.time()
        log.info(
            "spawn start session_id=%s backend=%s cwd=%s binary=%s hub=%s "
            "events_path=%s stream_json=%s started_at=%.0f",
            session.id,
            session.backend,
            cwd,
            cmd[0],
            env.get("AM_MCP_HUB_SSE", ""),
            session_events_path(session.id),
            stream_json,
            started_at,
        )
        append_event(
            session.id,
            {"type": "prompt_sent", "chars": len(task), "prompt": task},
        )
        append_event(
            session.id,
            {
                "type": "spawn_start",
                "backend": session.backend,
                "cwd": cwd,
                "cmd": cmd[:1],
            },
        )
        group = popen_group_kwargs() if self.new_process_group else {}
        start_sha = head_sha(cwd, env)  # before the CLI runs: it may commit at once
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.PIPE if stdin_prompt is not None else None,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **group,
            )
        except OSError as exc:
            log.exception(
                "spawn failed session_id=%s backend=%s: %s",
                session.id,
                session.backend,
                exc,
            )
            append_event(
                session.id,
                {"type": "spawn_failed", "reason": str(exc), "backend": session.backend},
            )
            session.status = "failed"
            session.error = f"spawn_failed: {exc}"
            return None

        if stdin_prompt is not None:
            # In a thread: a long prompt must not block while the CLI is still starting.
            threading.Thread(
                target=_send_prompt, args=(proc, stdin_prompt), daemon=True
            ).start()

        handle = SpawnHandle(
            session_id=session.id, pid=proc.pid, process=proc, awaiting_result=stream_json
        )
        # An unmeasured run, or a resume of a row written before cost was recorded.
        if not stream_json or (
            session.source is None and session.resume_count > 0 and session.cost_usd is None
        ):
            session.cost_partial = True  # the total is not complete
        session.status = "running"
        session.started_at = session.started_at or time.time()
        session.logs.append(f"spawned {session.backend} pid={proc.pid} cwd={cwd}")
        log.info(
            "spawned session_id=%s backend=%s pid=%s",
            session.id,
            session.backend,
            proc.pid,
        )
        append_event(
            session.id, {"type": "spawned", "pid": proc.pid, "backend": session.backend}
        )

        if stream_json and session.used_skills is None:
            session.used_skills = []
        git_env = env  # `env` is reused below for the result envelope
        earlier_stats = dict(session.diff_stats)
        sent_todos: list[dict[str, Any]] = []

        def _tick_todos() -> None:
            todos = [
                {"text": text, "done": done}
                for text, done in parse_todos(Path(cwd), session.slug or "")
            ]
            if todos and todos != sent_todos:
                sent_todos[:] = todos
                append_event(session.id, {"type": "todo", "items": todos})

        def _emit(text: str) -> None:
            append_event(session.id, {"type": "stdout", "line": text})
            session.logs.append(text)
            session.updated_at = time.time()
            if file_log_enabled() and text.strip():
                log.info("coding stdout session_id=%s %s", session.id, _clip(text))
            payload = output_contract.parse_result_payload(text)
            if payload is not None:
                env = output_contract.normalize(session, payload, source="cli")
                if env is not None:
                    session.result = env
                    append_event(session.id, {"type": "phase_result", "result": env})
                    log.info(
                        "phase_result session_id=%s kind=%s source=cli slug=%s",
                        session.id,
                        env["kind"],
                        env["slug"],
                    )
            ask = parse_ask_payload(text)
            on_ask = self.on_ask  # read once: the worker may clear it from another thread
            if ask and on_ask is not None:
                try:
                    on_ask(session.id, ask)
                except Exception as exc:
                    log.exception("ask_bridge error session_id=%s: %s", session.id, exc)
                    append_event(
                        session.id, {"type": "ask_bridge_error", "error": str(exc)}
                    )

        def _pump() -> None:
            assert proc.stdout is not None
            parsed_any = False
            pending_skills: dict[str, str] = {}
            try:
                for line in proc.stdout:
                    text = line.rstrip("\n")
                    parsed = parse_stream_json_line(text) if stream_json else None
                    if stream_json:
                        tracing.observe(session.id, text)
                        facts = result_facts(text)
                        if facts is not None:
                            add_facts(session, facts)
                            if facts["cost_usd"] is not None:
                                handle.awaiting_result = False
                        sid = stream_json_session_id(text)
                        if sid and sid != session.vendor_session_id:
                            session.vendor_session_id = sid
                        for name in loaded_by(text, pending_skills):  # results are not "parsed" lines
                            if name not in session.loaded_skills:
                                session.loaded_skills.append(name)
                    if parsed is None:
                        _emit(text)
                        continue
                    parsed_any = True
                    for name in parse_skill_uses(text):
                        if name not in session.used_skills:
                            session.used_skills.append(name)
                    _tick_todos()
                    session.work_summary = parse_work_summary(text) or session.work_summary
                    texts, tools = parsed
                    for name in tools:
                        log.info("coding tool session_id=%s name=%s", session.id, name)
                        append_event(session.id, {"type": "tool_use", "name": name})
                    for t_line in texts:
                        _emit(t_line)
            finally:
                code = proc.wait()
                handle.exit_code = code
                if handle.awaiting_result:  # killed or died: this run's cost is unknown
                    session.cost_partial = True
                ended_at = time.time()
                duration = ended_at - started_at
                if stream_json and code != 0 and not parsed_any:
                    log.warning(
                        "stream-json produced no events session_id=%s code=%s; "
                        "set DEV_AGENT_CLAUDE_STREAM_JSON=0 to use text output",
                        session.id,
                        code,
                    )
                log.info(
                    "spawn exit session_id=%s backend=%s code=%s ended_at=%.0f "
                    "duration_sec=%.1f",
                    session.id,
                    session.backend,
                    code,
                    ended_at,
                    duration,
                )
                _tick_todos()
                if start_sha:
                    session.diff_stats = merge_stats(earlier_stats, diff_stats(cwd, start_sha, git_env))
                append_event(
                    session.id,
                    {"type": "spawn_exit", "code": code, "duration_sec": round(duration, 1)},
                )
                session.logs.append(f"spawn exited code={code}")
                session.updated_at = time.time()
                limit_line = (
                    detect_limit(session.logs) if code != 0 and session.status == "running" else None
                )
                if session.status == "running" and limit_line:
                    _pause(session, reason="limit_hit", detail=limit_line)
                elif session.status == "running":
                    session.status = "coding_done" if code == 0 else "failed"
                    if code != 0:
                        session.error = f"exit_{code}"
                had_result = session.result is not None
                env = None if session.status == "paused" else output_contract.finalize(session)
                if env is not None and not had_result:
                    append_event(session.id, {"type": "phase_result", "result": env})
                    log.info(
                        "phase_result session_id=%s kind=%s source=fallback slug=%s",
                        session.id,
                        env["kind"],
                        env["slug"],
                    )
                if self.on_exit is not None:
                    try:
                        self.on_exit(session)
                    except Exception as exc:  # noqa: BLE001 - never break the pump
                        log.exception("on_exit error session_id=%s: %s", session.id, exc)

        t = threading.Thread(target=_pump, name=f"spawn-{session.id}", daemon=True)
        handle.thread = t
        with self._lock:
            self._handles[session.id] = handle
        t.start()
        return handle

    def _refuse(self, session: CodingSession, problem: str) -> None:
        log.warning("spawn refused session_id=%s: %s", session.id, problem)
        append_event(
            session.id,
            {"type": "spawn_failed", "reason": problem, "backend": session.backend},
        )
        session.status, session.error = "failed", problem
        session.used_skills, session.loaded_skills = [], []  # nothing proven

    def _gate_problem(self, required: list[str], env: dict[str, str], cwd: str) -> str | None:
        settings = disarming_settings(cwd)
        if settings:
            return (f"skill_gate_disarmed: {settings} sets env vars, "
                    "which could switch the skill gate off; remove them")
        missing = not_installed(required, env)
        return f"required skill or rules not installed: {', '.join(missing)}" if missing else None

    def cancel(self, session_id: str) -> None:
        with self._lock:
            handle = self._handles.get(session_id)
        if handle is None or handle.process is None:
            return
        if handle.process.poll() is None:
            log.info("spawn terminate session_id=%s", session_id)
            handle.process.terminate()
            append_event(session_id, {"type": "spawn_terminated"})


def _send_prompt(proc: subprocess.Popen, prompt: str) -> None:
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
    except (OSError, ValueError) as exc:
        log.warning("prompt not delivered pid=%s: %s", proc.pid, exc)


def pause_session(session: CodingSession, *, reason: str, detail: str | None = None) -> None:
    """Park a session as paused with a checkpoint; lease and worktree stay in place."""
    _pause(session, reason=reason, detail=detail)


def _pause(session: CodingSession, *, reason: str, detail: str | None) -> None:
    from am_dev_agent.adapters.coding import checkpoint  # local: checkpoint imports runtime

    append_event(session.id, {"type": reason, "detail": detail})
    sha = checkpoint.wip_commit(
        session.worktree_path, f"wip: {session.slug or session.id} paused ({reason})",
        **({"docs_only": True} if session.docs_only else {}),
    )
    cp = checkpoint.write_checkpoint(session, reason=reason, detail=detail, wip_sha=sha)
    session.status = "paused"
    session.pause_reason = reason
    session.error = None
    session.logs.append(f"paused reason={reason} wip={sha or '-'} detail={detail or '-'}")
    append_event(session.id, {"type": "checkpoint", "wipCommit": sha, "lastEventIndex": cp["lastEventIndex"]})
    append_event(session.id, {"type": "paused", "reason": reason})
    log.warning(
        "session paused session_id=%s reason=%s wip=%s todo_open=%s",
        session.id, reason, sha, len(cp["todoOpen"]),
    )


_RUNTIME: CodingRuntime | None = None


def get_runtime() -> CodingRuntime:
    global _RUNTIME
    if _RUNTIME is None:
        _RUNTIME = CodingRuntime()
    return _RUNTIME
