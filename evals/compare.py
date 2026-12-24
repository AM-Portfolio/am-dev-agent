"""What got better, worse or stayed between two runs.

    python -m evals.compare <run-a> <run-b>
"""

from __future__ import annotations

import sys

from evals.clients import Langfuse


def compare(before: dict[str, dict[str, float]], after: dict[str, dict[str, float]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"worse": [], "better": [], "unchanged": [], "only_one_run": []}
    for case in sorted(before.keys() | after.keys()):
        a, b = before.get(case, {}), after.get(case, {})
        for name in sorted(a.keys() | b.keys()):
            if name not in a or name not in b:
                out["only_one_run"].append(f"{case} {name}")
            elif a[name] == b[name]:
                out["unchanged"].append(f"{case} {name} {a[name]:g}")
            else:
                key = "better" if b[name] > a[name] else "worse"
                out[key].append(f"{case} {name} {a[name]:g} -> {b[name]:g}")
    return out


if __name__ == "__main__":
    lf = Langfuse()
    for title, rows in compare(lf.run_scores(sys.argv[1]), lf.run_scores(sys.argv[2])).items():
        print(f"{title}: {len(rows)}", *rows, sep="\n  ")
