"""Load prompt text from plain files so operators can read and edit it.

Files live in ``am_dev_agent/prompts/<name>.md`` (shipped inside the package).
Set ``DEV_AGENT_PROMPTS_DIR`` to read them from another folder instead.

Placeholders are ``{key}`` for keys passed to :func:`load_prompt`. Every other
brace (for example the JSON in the output contracts) is left untouched, so
files never need doubled braces.
"""

from __future__ import annotations

import os
from pathlib import Path

_PACKAGE_PROMPTS = Path(__file__).resolve().parents[2] / "prompts"


def prompts_dir() -> Path:
    raw = os.environ.get("DEV_AGENT_PROMPTS_DIR", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return _PACKAGE_PROMPTS


def load_prompt(name: str, /, **values: str) -> str:
    """Return ``prompts/<name>.md`` with ``{key}`` placeholders filled in.

    Raises ``FileNotFoundError`` naming the file when it is missing, so a bad
    deploy fails loudly instead of sending an empty prompt.
    """
    path = prompts_dir() / f"{name}.md"
    if not path.is_file():
        raise FileNotFoundError(f"prompt file not found: {path}")
    text = path.read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{" + key + "}", str(value))
    return text
