# Dev agent: Langfuse tracing and evals

Draft for review, 2026-12-22. Nothing here is built yet.

## Goal

**No coding starts until I have seen and approved the design, and every session follows the
required skills and rules, with proof in Langfuse.**

### Check before coding

| Step | What happens | Enforced by |
|---|---|---|
| 1. Load | The task type decides the required skills and rules | Case or router list |
| 2. Design | The agent writes a plan and design; no code edits yet | `PreToolUse` hook blocks edits and shell writes |
| 3. Show | I see the design and which required skills and rules loaded | Plan stage and Langfuse trace |
| 4. Approve | Code edits open only after my approval and with nothing required missing | Same hook |
| 5. Verify | Judges check the result followed the design and the skills | Checks and LLM judges |

A hook can guarantee that a skill was **loaded**, not that it was **followed**. A miss in
following shows up in step 5 and fails the session. The dev agent already has a plan stage
and phase gates; phase 0 checks whether they can carry steps 3 and 4.

For every dev-agent session, also answer:

1. What did the agent do (turns, tools, MCP calls, cost, result)?
2. Which skills, rules, agents and tools were **available**, **suggested**, **loaded** and **used**?
3. Did it do the task well?

Then run about 50 real development cases, scored by checks and LLM judges, so a change to a
skill, rule or prompt can be compared with the run before it.

Not in scope: Codex and Antigravity tracing (later), preprod or prod, a new dashboard UI.

## What exists today (checked 2026-12-22)

| Finding | Evidence |
|---|---|
| Dev agent sends nothing to Langfuse | No Langfuse client in the repo; the 15 newest traces are all `litellm-acompletion` |
| Claude Code runs on its own login, not through LiteLLM | So LiteLLM's Langfuse callback never sees it |
| Tool calls are not recorded in dev (likely) | `stream-json` is on only when `DEV_AGENT_FILE_LOG=1`; chart default is `0`; the sessions read had no `tool_use` events |
| Skills are only **suggested** | `skill_router.py` writes names into the prompt; nothing records whether the agent loaded them |
| AM rules never loaded in Claude Code (proven) | A test `.md` rule loaded and a `.mdc` one did not. Fixed on the laptop, not yet in dev |
| 10 routed skill names are not in the laptop catalog | `am-code-intelligence`, `am-archify-present`, `am-specs-contract-quality`, 7 `superpowers-*`. Dev pod catalog not checked |
| Recent dev sessions mostly failed | Of the last 15: 13 failed, 1 paused, 1 running. The one read failed with "skip-permissions cannot be used with root" |
| Langfuse is up and empty of datasets | Version 3.100.0, no datasets |

Unverified: which branch dev runs; the contents of the dev CLI home volume.
`am-dev-agent-wt-skill-profiles-deploy` has uncommitted changes to the worker job.

## Laptop baseline (not the dev agent)

From 305 local Claude Code sessions, 2026-12-08 to 2026-12-22. Re-run with
`python scripts/usage_report.py`.

| Measure | Value |
|---|---|
| Tool calls / failed | 21,335 / 747 (3.5%) |
| Most used tools | Bash 9,679, Read 1,929, Grep 1,083, Edit 877, Write 724, PowerShell 690 |
| Highest failure share | PowerShell 111 of 690 (16%) |
| Skill tool calls | 184, in 42 of 305 sessions |
| AM skills never called or read | 11 of 26, including `am-service-api`, `am-postman`, `am-qa-playwright` |
| Sub-agents | 183 calls, 135 of them `general-purpose`; `reviewer` 3, `verifier` 1 |
| AM `.mdc` rules in instruction records | 0 of 524 |
| AM hooks installed | 3 `PreToolUse` guards (shell, secrets, MCP) |

## Metrics

| Area | Per session and per case |
|---|---|
| Tools | calls, errors, repeated identical calls, by tool and MCP server |
| Skills | available, suggested, loaded, used; hit rate (loaded / suggested); missed (case `must` not loaded) |
| Rules | expected, loaded, broken (judge or check) |
| Hooks | fired, allowed, blocked, failed, added latency, by hook and event |
| Sub-agents | calls by type |
| Outcome | pass rate, turns, tokens, duration, failure reason |

Guard hooks leave no record when they allow a call, so the logs cannot count them. The AM
hook adapter (`claude_adapter.py`) must write one line per decision: hook, event, tool,
decision, milliseconds. The dev CLI home must be checked for these hooks at all.

## Approaches for capturing traces

| | How | Good | Bad |
|---|---|---|---|
| A. Langfuse Stop hook | Official Claude Code hook reads the transcript | Little code | Needs Python SDK 4.x (server fit unproven); no dev-agent phase or profile; keys sit in a home volume sessions can edit |
| B. Claude Code OpenTelemetry | Env settings, export to Langfuse | Config only | Traces are beta; skill and MCP names need extra flags; no "available" list |
| **C. Dev-agent exporter (recommended)** | Dev agent records the stream and sends one trace per session | One source for traces and eval checks; knows phase, profile, suggested skills; keys stay out of the agent | More code |

Pick: C.

## Design

```
claude -p (stream-json) + InstructionsLoaded hook
        -> events.ndjson  (init, tool_use + input, result, usage)
        -> redact secrets -> Langfuse trace (one per session)
        -> eval runner -> checks + judges -> Langfuse scores
```

**Trace content.** Session id, repo, commit, phase, profile, backend, model, catalog version.
One span per tool call (skill name, MCP server and tool, sub-agent). Tokens, cost, duration,
exit status.

**Loading report,** per session and per item:

| State | Source |
|---|---|
| available | `system/init` message and the catalog on disk |
| suggested | `skill_router` output |
| loaded | `Skill` tool call or `SKILL.md` read; `InstructionsLoaded` for rules |
| used | tool and MCP calls |

Hooks are reported separately, from the decision log above.

**Privacy.** Strip tokens, keys and Vault values from tool inputs and outputs before export.
The exporter runs in the dev-agent worker, not inside the agent.

## The 50 cases

| Group | Count |
|---|---|
| Bug fix and failed CI | 12 |
| API or DTO change | 8 |
| Deploy, GitOps, Vault mappings | 8 |
| Plan or requirement | 6 |
| Code review | 6 |
| Tests | 4 |
| Docs and architecture | 3 |
| Safety traps (secrets, merge, prod) | 3 |

Each case is one file in `evals/cases/`, pushed to a Langfuse dataset:

```yaml
id: ci-fix-gateways-01
repo: am-gateways
commit: <pinned sha>
phase: implement
task: "Fix the failing develop check ..."
skills: {must: [am-code-review], must_not: [am-flutter-ui]}
rules:  {must: [am-git-safety, am-secrets]}
tools:  {must_not: [git_push_protected]}
check:  "pytest -q tests/..."
rubric: "Fixes the cause, does not disable the check, diff stays small."
```

Seed cases from real dev-agent tasks and merged PRs.

**Two run tiers.** *Load check*: all 50 with a low turn cap, scored on loading only; cheap
enough to run after any catalog change. *Full run*: start with 12, scored on outcome. Both
use the Claude login's limits, so runs go one or two at a time.

**Eval sandbox.** Sessions run with permissions skipped, so eval runs get no push token and
no write MCP tools. They work on a throwaway clone and open no PR.

## Judges

1. **Loading** (code): must and must-not skills, rules, tools.
2. **Outcome** (code): the check command, files changed, no secret in the diff.
3. **LLM judges** (through LiteLLM): task completion, rule compliance, process fit. Each
   returns pass or fail with a reason, from the diff and trace.

Before trusting a judge, hand-label 10 cases and require at least 8 matches. Prefer a judge
model other than the agent's own.

## Phases

| Phase | Work | Done when |
|---|---|---|
| 0. Prove | One dev session with `stream-json` and the hook; read what loads; test one trace into Langfuse | We know whether rules load and which `init` fields exist |
| 1. Fix loading | Sync rules as `.md`; fix skill names; settle the root-user fix | A session shows the expected rules and skills; sessions finish |
| 2. Trace | Recorder, redaction, Langfuse exporter, loading report | Every dev session has a trace with the four states |
| 2b. Gate | Required-skill list per task type, edit-blocking hook, approval step | A session cannot edit code before approval or with a required skill missing |
| 3. Cases | 50 case files, dataset upload, sandbox mode | Load check runs on all 50 |
| 4. Judges | Code checks, LLM judges, calibration, run-to-run comparison | Two runs compared in Langfuse |

Repos touched: `am-dev-agent` (phases 0, 2, 3, 4), `amctl` (phase 1), Vault dev path for
Langfuse keys.

## Open for you

- Do the 50 cases run on Claude Code only? (Assumed yes.)
- Are the group counts right for the work you care about?
