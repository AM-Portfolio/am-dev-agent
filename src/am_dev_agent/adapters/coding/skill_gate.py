"""PreToolUse hook: nothing that can change things runs until the required skills are loaded.

Claude Code runs this file on its own (`python -I skill_gate.py <skill>...`), so it
may import only the standard library. Exit 2 blocks the tool; any failure blocks too.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

# Reading and loading. Everything else, new tools included, waits for the skills.
OPEN_TOOLS = frozenset({"Read", "Grep", "Glob", "LS", "Skill", "ToolSearch", "TodoWrite"})


def _loaded(transcript_path: str) -> set[str]:
    """Skills whose Skill call did not fail."""
    calls: dict[str, str] = {}
    failed: set[str] = set()
    with open(transcript_path, encoding="utf-8") as fh:
        for line in fh:
            content = (json.loads(line).get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_use" and block.get("name") == "Skill":
                    calls[block.get("id")] = str(block.get("input", {}).get("skill") or "")
                elif block.get("type") == "tool_result" and block.get("is_error"):
                    failed.add(block.get("tool_use_id"))
    return {name for use_id, name in calls.items() if use_id not in failed}


def has_skill(used: set[str] | list[str], needed: str) -> bool:
    """A plugin skill is called "plugin:name"; a plain name matches either form."""
    return needed in used or (":" not in needed and needed in {u.split(":")[-1] for u in used})


def verdict(call: dict, required: list[str]) -> str | None:
    """Why the tool is blocked, or None."""
    if call.get("tool_name") in OPEN_TOOLS:
        return None
    used = _loaded(call["transcript_path"])
    missing = [s for s in required if not has_skill(used, s)]
    if not missing:
        return None
    return "Blocked: first load with the Skill tool: " + ", ".join(missing)


def write_settings(session_id: str, required: list[str]) -> str:
    """A settings file for this run only; nobody's own settings change."""
    folder = Path(tempfile.gettempdir()) / "dev-agent-gate"
    folder.mkdir(parents=True, exist_ok=True)
    command = " ".join(
        [f'"{Path(sys.executable).as_posix()}"', "-I", f'"{Path(__file__).resolve().as_posix()}"']
        + [f'"{name}"' for name in required]
    )
    path = folder / f"{session_id}.json"
    # A repo's own settings must not be able to turn hooks off; --settings outranks them.
    path.write_text(json.dumps({"disableAllHooks": False, "env": {"CLAUDE_CODE_SHELL_PREFIX": ""}, "hooks": {"PreToolUse": [
        {"matcher": "*", "hooks": [{"type": "command", "command": command, "onFailure": "block"}]}
    ]}}), encoding="utf-8")
    return str(path)


def main(argv: list[str]) -> int:
    try:
        reason = verdict(json.load(sys.stdin), argv)
    except Exception as exc:  # noqa: BLE001 - a broken gate must not open
        reason = f"Blocked: the skill gate could not check this call ({type(exc).__name__})."
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
