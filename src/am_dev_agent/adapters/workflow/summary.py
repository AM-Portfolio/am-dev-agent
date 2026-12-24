"""At-a-glance view of a work item, from its progress snapshot. Pure."""

from __future__ import annotations

from typing import Any

from am_dev_agent.adapters.coding.stream_detail import mask, merge_stats

_START = "<!-- dev-agent-summary -->"
_END = "<!-- /dev-agent-summary -->"
_MAX_FILES = 50


def build_summary(
    progress: dict[str, Any], *, against_target: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Totals and one row per stage. `against_target` is the true diff, when available;
    otherwise stage changes are added up, so reworked lines count more than once."""
    total = against_target or {}
    if not total:
        for stage in progress["stages"]:
            total = merge_stats(total, stage["changes"]) if stage["changes"]["files"] else total
    files = total.get("files", [])
    added = sum(f["added"] for f in files)
    removed = sum(f["removed"] for f in files)
    lines = added + removed
    return {
        "workId": progress["workId"],
        "repo": progress["repo"],
        "slug": progress["slug"],
        "state": progress["state"],
        "size": "S" if lines <= 100 else "M" if lines <= 500 else "L",
        "files": len(files),
        "added": added,
        "removed": removed,
        "changedFiles": files,
        "decisions": progress.get("decisions") or [],
        "stages": [
            {
                "name": s["name"],
                "status": s["status"],
                "skills": s["skills"]["used"],
                "missingSkills": s["skills"].get("missing") or [],
                "summary": s["summary"],
                "changes": s["changes"],
            }
            for s in progress["stages"]
        ],
    }


def _cell(text: str) -> str:
    """Agent text in a table cell: no table breaks, HTML markers or @mentions."""
    text = " ".join(str(text).split()).replace("|", "\\|")
    return text.replace("<", "&lt;").replace("@", "&#64;")


def _said(text: str) -> str:
    return _cell(mask(str(text)))


def _path(path: str) -> str:
    """A file name inside a code span: it must not end the span or look like our marker."""
    return " ".join(path.split()).replace("`", "'").replace("<!--", "<\\!--")


def _size(files: int, added: int, removed: int) -> str:
    return f"{files} file{'' if files == 1 else 's'}, +{added} -{removed}"


def render_markdown(summary: dict[str, Any]) -> str:
    out = [
        f"### Dev agent: {summary['slug']} (size {summary['size']}, "
        f"{_size(summary['files'], summary['added'], summary['removed'])})",
        "",
        "| Stage | Result | Skills used | Work done | Change |",
        "|---|---|---|---|---|",
    ]
    for stage in summary["stages"]:
        used = stage["skills"]
        skills = "not recorded" if used is None else ", ".join(used) or "none"
        if stage.get("missingSkills"):
            skills += f" (missing: {', '.join(stage['missingSkills'])})"
        change = stage["changes"]
        size = (
            _size(len(change["files"]), change["added"], change["removed"])
            if change["files"] else "-"
        )
        out.append(
            f"| {stage['name']} | {stage['status']} | {_cell(skills)} "
            f"| {_cell(stage['summary']) or '-'} | {size} |"
        )
    if summary["changedFiles"]:
        out.append("")
        out += [
            f"- `{_path(f['path'])}` +{f['added']} -{f['removed']}"
            for f in summary["changedFiles"][:_MAX_FILES]
        ]
        if len(summary["changedFiles"]) > _MAX_FILES:
            out.append(f"- and {len(summary['changedFiles']) - _MAX_FILES} more")
    if summary.get("decisions"):
        out += ["", "Decisions:"]
        out += [
            f"- {_cell(d['stage'])}: {_said(d['question'])} -> **{_said(d['pick'])}** ({d['how']})"
            + (f": {_said(d['reason'])}" if d.get("reason") else "")
            for d in summary["decisions"][:_MAX_FILES]
        ]
    return "\n".join(out)


def with_summary(body: str, markdown: str) -> str:
    """`body` with the summary block added, or the earlier block replaced."""
    block = f"{_START}\n{markdown}\n{_END}"
    # The start nearest before the end marker: a stray earlier one is a person's text.
    end = body.find(_END)
    start = body.rfind(_START, 0, end) if end >= 0 else -1
    if start >= 0:
        return f"{body[:start]}{block}{body[end + len(_END):]}"
    return f"{body.rstrip()}\n\n{block}\n"


def summary_block(body: str) -> str | None:
    """The markdown inside the markers, or None."""
    _, start, rest = body.partition(_START)
    inner, end, _ = rest.partition(_END)
    return inner.strip("\n") if start and end else None
