"""Facts about one CLI run: skills it used, lines it changed."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("stream_detail")
_SKILL_FILE_RE = re.compile(r"([^/\\]+)[/\\]SKILL\.md$")


def loaded_by(line: str, pending: dict[str, str]) -> list[str]:
    """Skills proven loaded by this line: a Skill call whose result was not an error.

    `pending` carries calls still waiting for their result between lines.
    """
    try:
        blocks = json.loads(line)["message"]["content"]
    except (ValueError, KeyError, TypeError):
        return []
    names: list[str] = []
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "tool_use" and block.get("name") == "Skill":
            skill = (block.get("input") or {}).get("skill")
            if skill:
                pending[str(block.get("id"))] = str(skill)
        elif block.get("type") == "tool_result":
            skill = pending.pop(str(block.get("tool_use_id")), None)
            if skill and not block.get("is_error"):
                names.append(skill)
    return names


def parse_skill_uses(line: str) -> list[str]:
    """Skill names in one stream-json line: a Skill call, or a Read of a SKILL.md."""
    try:
        obj = json.loads(line)
        blocks = obj["message"]["content"] if obj.get("type") == "assistant" else []
    except (ValueError, KeyError, TypeError, AttributeError):
        return []
    names: list[str] = []
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            continue
        inputs = block.get("input") if isinstance(block.get("input"), dict) else {}
        if block.get("name") == "Skill" and inputs.get("skill"):
            names.append(str(inputs["skill"]))
        elif block.get("name") == "Read":
            found = _SKILL_FILE_RE.search(str(inputs.get("file_path") or ""))
            if found:
                names.append(found.group(1))
    return names


# One shell argument: quoted parts may hold spaces.
_ARG = r"""(?:"(?:\\.|[^"\\])*"?|'[^']*'?|[^\s;|&"']+)+"""
_SECRET_RE = re.compile(
    # tokens known by their prefix
    r"(\bgh[pousr]_[A-Za-z0-9]{16,}|\bgithub_pat_\w{16,}|\bsk-[\w-]{16,}|\bAKIA[0-9A-Z]{12,}"
    r"|\bhvs\.[\w-]{8,}|\bxox[abprs]-[\w-]{10,}|\beyJ[\w-]+\.[\w-]+\.[\w-]*"
    r"|\bglpat-[\w-]{16,}|\bAIza[\w-]{30,}|\b[ps]k-lf-[\w-]{8,}|\bamt_[\w-]{16,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----(?s:.*?)(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)"
    # named values: password=x, "password": "x y", LANGFUSE_SECRET_KEY=x
    r"|(?i:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)[\w.-]{0,60}"
    r"(?:\\?[\"'])?\s*(?:=|:(?!:))\s*"
    r"(?:(?P<escaped>\\[\"'])(?:(?!(?P=escaped)).)+(?:(?P=escaped)|$)"
    r"|(?P<quote>[\"'])(?:\\.|(?!(?P=quote))[^\\])+(?:(?P=quote)|$)|[^\s\"']{6,})"
    # headers, command flags, signed URLs, credentials inside a URL
    r"|(?i:\bbearer\s+|\bauthorization[\"']?\s*[:=]\s*[\"']?(?:basic|token)\s+)[\w.+/=~-]{8,}"
    r"|(?i:--(?:password|passwd|token|secret|client-secret|api-?key|cookie))(?:\s+|=)" + _ARG +
    r"|(?i:\b(?:set-)?cookie:\s*)[^\"'\r\n]*=[^\"'\r\n]*"
    r"|(?<!\S)(?:-u\s*|--user(?:\s+|=))(?:\"[A-Za-z_$][^\"\s:=]*:[^\"]*\"?|'[A-Za-z_$][^'\s:=]*:[^']*'?"
    r"|[A-Za-z_$][^\s:\"'=]*:" + _ARG + r")"
    r"|(?<!\S)-(?i:password)\s+" + _ARG +
    r"|(?i:\bsshpass\s+-p)\s*" + _ARG +
    r"|(?i:[?&](?:sig|signature|x-amz-signature|x-amz-credential|key)=)[^&\s\"']+"
    r"|(?<=://)[^/\s@?#\"']+(?=@))"
)
_MAX_COUNTED_BYTES = 2 * 1024 * 1024


def mask(text: str) -> str:
    return _SECRET_RE.sub("***", text)


def parse_work_summary(line: str) -> str:
    """First line of the CLI's final answer, short and with key-like text masked."""
    try:
        obj = json.loads(line)
        text = obj["result"] if obj.get("type") == "result" else ""
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""
    for row in str(text).splitlines():
        row = row.strip().strip("#*>- ").strip()
        if row and not row.startswith(("DEV_AGENT_", "{", "`", "|")):
            return _SECRET_RE.sub("***", row)[:200]
    return ""


def _git(worktree: Path | str, env: dict[str, str] | None, *args: str) -> str | None:
    """The agent controls the worktree config: `env` should carry no credentials."""
    if not (Path(worktree) / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(worktree), "-c", "core.quotepath=off", "-c", "core.fsmonitor=", *args],
            env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def head_sha(worktree: Path | str, env: dict[str, str] | None = None) -> str | None:
    return (_git(worktree, env, "rev-parse", "HEAD") or "").strip() or None


def _new_file_lines(path: Path) -> int:
    try:
        if path.is_symlink() or path.stat().st_size > _MAX_COUNTED_BYTES:
            return 0
        data = path.read_bytes()
    except OSError:
        return 0
    if b"\0" in data:
        return 0
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def diff_stats(
    worktree: Path | str, base: str | None, env: dict[str, str] | None = None
) -> dict[str, Any]:
    """Lines changed since `base`, committed or not. A binary or very large new file
    counts as 0. Never raises: it runs while a session is being closed."""
    try:
        return _diff(worktree, base, env)
    except Exception:  # noqa: BLE001
        log.exception("line count failed in %s", worktree)
        return {}


def _diff(worktree: Path | str, base: str | None, env: dict[str, str] | None) -> dict[str, Any]:
    if not base:
        return {}
    tracked = _git(
        worktree, env, "diff", "--numstat", "-z", "--no-renames", "--no-ext-diff", "--no-textconv",
        base,
    )
    if tracked is None:
        return {}
    files = []
    for row in filter(None, tracked.split("\0")):
        added, removed, path = row.split("\t", 2)
        files.append({"path": path,
                      "added": int(added) if added.isdigit() else 0,
                      "removed": int(removed) if removed.isdigit() else 0})
    new = _git(worktree, env, "ls-files", "-z", "--others", "--exclude-standard") or ""
    files += [{"path": p, "added": _new_file_lines(Path(worktree) / p), "removed": 0}
              for p in new.split("\0") if p]
    return _totals(files)


def merge_stats(earlier: dict[str, Any], later: dict[str, Any]) -> dict[str, Any]:
    """Add up two runs of the same session."""
    files: dict[str, dict[str, Any]] = {}
    for row in [*earlier.get("files", []), *later.get("files", [])]:
        kept = files.setdefault(row["path"], {"path": row["path"], "added": 0, "removed": 0})
        kept["added"] += row["added"]
        kept["removed"] += row["removed"]
    return _totals(list(files.values())) if files else (later or earlier)


def _totals(files: list[dict[str, Any]]) -> dict[str, Any]:
    return {"files": sorted(files, key=lambda f: f["path"]),
            "added": sum(f["added"] for f in files),
            "removed": sum(f["removed"] for f in files)}
