# PLAN — gate-check-plan-only-write-a-desi-d90ab9
| Field | Value |
|---|---|
| Kind / lead / env | feature (docs only) / am-dev-agent / no deploy |
| Branch | feature/gate-check-plan-only-write-a-desi-d90ab9 |
| Delivery / Design / Overall | not scored (one-line gate check) |
| Agent satisfied | no |

**Goal:** name the health URL in one README line. Plan only; only `docs/` changes in this session.
**Design:** in `README.md`, "Tier A" section, after the PowerShell code block, add:
``Health check: `GET http://127.0.0.1:8095/api/v1/dev-agent/health` ``
**Verified:** route in `src/am_dev_agent/features/health/api.py`; port 8095 in `README.md` and `Dockerfile`.
**Check at implement:** `pytest tests/features/test_health.py`; diff is README only (plus its blank separator).
**Out of scope:** code, Helm, deploy, Postman, draw.io, UI. **Open questions:** none.
