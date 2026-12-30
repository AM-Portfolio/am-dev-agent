# Dev-agent evals

Cases are in `cases/*.yaml`; git is the source. This slice has 10 design (plan) cases.
Review them before the first sync.

## Run

The runner works only inside the cluster (`deploy/dev-eval-job.yaml`): it starts sessions through
the API's `/mcp` route with `DEV_AGENT_URL` set to the service address. `sync`, `judges` and
`compare` need `LANGFUSE_HOST`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`; the judge also needs
`LITELLM_BASE_URL`, `LITELLM_API_KEY` and `EVAL_JUDGE_MODEL`.

```powershell
python -m evals.sync
python -m evals.run baseline --cap 20
python -m evals.judges baseline --grades grades.json
python -m evals.compare baseline next
```

`run` stops at the spending cap or the daily limit; run it again to resume. It refuses a server
whose PR mode is not `stub`, and asks for sessions that never push their branch.

## Not yet run against a live system

The Langfuse and LiteLLM calls are tested against fakes only.
