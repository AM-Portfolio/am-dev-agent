# Plan: name the health URL in README
| kind | slug | env | lead repo | branch | Agent satisfied |
|---|---|---|---|---|---|
| feature (docs) | gate-check-2-plan-only-write-a-de-06ebc0 | local (no deploy) | am-dev-agent | feature/gate-check-2-plan-only-write-a-de-06ebc0 | no |

**Source:** task text (greenfield). Catalog: am-dev-agent (repo, local). Read README.md, .am.yaml, docs/AI.md.
**Current:** `GET /api/v1/dev-agent/health` (`src/am_dev_agent/features/health/api.py:12`), port 8095; README never names it.
**Change (at implement):** in `README.md`, "Tier A" code block, add after the `# → http://127.0.0.1:8095` line:
`# health → http://127.0.0.1:8095/api/v1/dev-agent/health`
**Out of scope:** code, Helm, deploy, other README edits. This plan stage changes `docs/` only.
**Verify:** diff is one added README line; `pytest -q tests/features/test_health.py` passes; URL matches the route.
**N/A:** draw.io, feature map, first-run, latency, corner matrix, UI preview, Postman (one docs line).
**Open questions:** none.
