# README: name the test command
| kind | repo | env | branch | status |
|---|---|---|---|---|
| feature (docs only) | am-dev-agent | n/a | feature/names-check-plan-only-write-a-des-e987ae | plan, awaiting review |

**Names:** `am-dev-agent` matches `.am.yaml` name, release and service.
**Found:** README.md Tier A block already has `pytest -q`; CI runs `python -m pytest tests -q`.
**Change:** add one line in README.md under `## Local`, before `### Tier A`:
``Run tests: `python -m pytest tests -q` (after `pip install -e ".[dev,mcp]"`).``
**Why:** visible without reading the PowerShell block; same command as CI. CI installs more extras.
**Alternative:** no change, since the command is already there.
**Verify at implementation:** run the command; the README diff is one added line. No new unit test.
