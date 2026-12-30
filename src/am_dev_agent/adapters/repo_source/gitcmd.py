"""Subprocess git for repo sources, with token auth through a GIT_ASKPASS helper only.

The helper script reads GIT_TOKEN from the environment when git calls it, so the token
is never in a command line, a URL, .git/config, the script file or a log line.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import weakref
from pathlib import Path

from am_dev_agent.shared.errors import BadRequestError
from am_dev_agent.shared.logging_setup import get_logger

log = get_logger("repo_source")

TOKEN_ENV = "GIT_TOKEN"
_ASKPASS = (
    "#!/bin/sh\n"
    'case "$1" in\n'
    "  [Uu]sername*) echo x-access-token ;;\n"
    f'  *) printf \'%s\\n\' "${TOKEN_ENV}" ;;\n'
    "esac\n"
)
_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")


def check_repo_name(repo: str) -> str:
    name = (repo or "").strip()
    if not _NAME_RE.match(name) or name.endswith(".git") or ".." in name:
        raise BadRequestError(f"repo must be a single catalog name, got {repo!r}")
    return name


def check_branch_name(branch: str) -> str:
    name = (branch or "").strip()
    if not name or name.startswith("-") or ".." in name or any(c in name for c in " ~^:?*[\\"):
        raise BadRequestError(f"invalid branch name {branch!r}")
    return name


# GitHub/http, ssh and file:// wording for a remote that is not there.
_MISSING_REPO_RE = re.compile(
    r"repository not found|repository '[^']*' not found|does not appear to be a git repository",
    re.IGNORECASE,
)


def is_missing_repo(exc: BaseException) -> bool:
    """Whether a failed git call says the remote repository does not exist (or is hidden)."""
    return bool(_MISSING_REPO_RE.search(str(exc)))


def remote_url(base_url: str, repo: str) -> str:
    base = (base_url or "").rstrip("/")
    if not base:
        raise BadRequestError("DEV_AGENT_GIT_BASE_URL is not set")
    m = re.match(r"^[a-z][a-z0-9+.-]*://([^/]*)", base, re.IGNORECASE)
    if m and "@" in m.group(1) and base.lower().startswith(("http://", "https://")):
        raise BadRequestError("DEV_AGENT_GIT_BASE_URL must not carry credentials")
    return f"{base}/{check_repo_name(repo)}.git"


class GitRunner:
    """Runs git with hooks off, no terminal prompts, and the askpass helper for network calls."""

    def __init__(self, token: str | None = None) -> None:
        # Held here, read once: the worker strips GIT_TOKEN from the CLI's environment.
        self._token = os.environ.get(TOKEN_ENV, "") if token is None else token
        self._dir: Path | None = None
        self._finalizer: weakref.finalize | None = None

    def askpass_path(self) -> Path:
        if self._dir is None:
            d = Path(tempfile.mkdtemp(prefix="dev-agent-askpass-"))
            os.chmod(d, 0o700)
            script = d / "askpass.sh"
            with open(script, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(_ASKPASS)
            os.chmod(script, 0o700)
            self._dir = d
            self._finalizer = weakref.finalize(self, shutil.rmtree, str(d), True)
        return self._dir / "askpass.sh"

    def close(self) -> None:
        if self._finalizer is not None:
            self._finalizer()
        self._dir = None
        self._finalizer = None

    def run(
        self,
        args: list[str],
        *,
        cwd: Path | None = None,
        network: bool = False,
        input_text: str | None = None,
        log_output: bool = True,
        check: bool = True,
        timeout: float | None = None,
    ) -> str:
        """timeout: seconds before git is killed (subprocess.TimeoutExpired is raised)."""
        token = self._token
        cmd = ["git", "-c", "core.hooksPath="]
        env = dict(os.environ)
        env.pop(TOKEN_ENV, None)  # only network calls get the token, via askpass
        env["GIT_TERMINAL_PROMPT"] = "0"
        if network and token:
            # Only our helper answers: no credential manager, no tty prompt.
            cmd += ["-c", "credential.helper="]
            env["GIT_ASKPASS"] = str(self.askpass_path())
            env[TOKEN_ENV] = token
        cmd += args
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            env=env,
            input=input_text,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        shown = _redact(" ".join(args[:4]), token)
        if proc.returncode != 0:
            err = _redact((proc.stderr or proc.stdout or "").strip(), token)
            if check:
                log.error("git failed cwd=%s cmd=%s err=%s", cwd, shown, err[:300])
                raise BadRequestError(f"git {shown} failed: {err[:500]}")
            log.debug("git nonzero cwd=%s cmd=%s err=%s", cwd, shown, err[:300])
            return ""
        out = (proc.stdout or "").strip()
        if log_output:
            log.debug("git ok cwd=%s cmd=%s", cwd, shown)
        return out


def _redact(text: str, token: str) -> str:
    return text.replace(token, "***") if token else text
