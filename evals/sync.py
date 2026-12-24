"""Copy the cases in git to the Langfuse dataset. Safe to run again: items are upserted by id."""

from __future__ import annotations

from evals import cases as cases_mod
from evals.clients import DATASET, Langfuse


def sync(cases: list, lf) -> None:
    lf.create_dataset(DATASET)
    for case in cases:
        lf.upsert_item(f"dev-agent-{case.id}", {
            "datasetName": DATASET, "input": {"task": case.task},
            "expectedOutput": case.expect, "metadata": case.to_dict(),
        })


if __name__ == "__main__":
    found = cases_mod.load()
    sync(found, Langfuse())
    print(f"synced {len(found)} cases to {DATASET}")
