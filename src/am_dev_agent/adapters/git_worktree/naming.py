"""Branch / worktree naming — one branch per piece of work (am-requirement convention).

feature/<slug> or fix/<slug>, worktree dir wt-<slug>. The slug is derived from the
task (or given explicitly) and never contains a session id, so two sessions on the
same work resolve to the same branch and can reuse one worktree.
"""

from __future__ import annotations

import hashlib
import re
import time

_MAX_SLUG = 40
_FIX_RE = re.compile(r"\b(debug|bug|fix|root.?cause|incident)\b", re.I)
_LEAD_FIX_RE = re.compile(r"^(fix|bug|debug)(-|$)")


def _kebab(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip().lower()).strip("-")


def kind_for(task: str) -> str:
    """`fix` for bug-like tasks, else `feature` (same keywords as the skill router)."""
    return "fix" if _FIX_RE.search(task or "") else "feature"


def derive_slug(task: str, explicit: str | None = None, *, kind: str | None = None) -> str:
    """Stable kebab slug, at most 40 chars. Truncated slugs get a short hash so two
    long tasks with the same prefix do not collapse onto one branch."""
    raw = explicit if (explicit or "").strip() else task
    slug = _kebab(raw)
    if (kind or kind_for(task)) == "fix" and not (explicit or "").strip():
        # fix/fix-qa -> fix/qa
        stripped = _LEAD_FIX_RE.sub("", slug, count=1).strip("-")
        slug = stripped or slug
    if not slug:
        return "task"
    if len(slug) > _MAX_SLUG:
        digest = hashlib.sha1(raw.strip().encode("utf-8")).hexdigest()[:6]
        slug = f"{slug[: _MAX_SLUG - 7].rstrip('-')}-{digest}"
    return slug


def branch_for(kind: str, slug: str) -> str:
    return f"{'fix' if kind == 'fix' else 'feature'}/{slug}"


def worktree_dir_for(
    slug: str, *, repo: str | None = None, date_str: str | None = None
) -> str:
    if repo:
        day = date_str or time.strftime("%Y%m%d")
        return f"{repo}-{day}-{slug}"
    return f"wt-{slug}"
