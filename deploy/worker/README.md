# Worker image

The image the API's session Jobs run (`python -m am_dev_agent.worker.run_session <id>`). It is **not** a Helm service:
its entrypoint is a one-shot, so as a Deployment it would crash-loop. The API reads the image name from the Vault key
`DEV_AGENT_WORKER_IMAGE` and creates one Kubernetes Job per session (`adapters/dispatch/job_manifest.py`).

`Dockerfile` here is a copy of the root `Dockerfile.worker`. The original stays; `tests/shared/test_deploy_layout.py` fails if
the two differ.

## Build and push (dev, from the laptop)

```
docker build -f deploy/worker/Dockerfile --build-arg DEV_AGENT_COMMIT=$(git rev-parse --short HEAD) -t ghcr.io/am-portfolio/am-dev-agent/am-dev-agent-worker:<tag> .
docker push ghcr.io/am-portfolio/am-dev-agent/am-dev-agent-worker:<tag>
```

## Roll out and roll back

1. Owner sets the Vault key `DEV_AGENT_WORKER_IMAGE` to the new tag (the agent tools cannot write Vault).
2. Restart the API so it reads the new value (`am deploy --env dev` with `-U`, or scale the API 0 then 1 through amctl).
3. Roll back by setting the old tag back and restarting the API. Jobs already running keep the image they started with.

The images the live dev cluster uses today were not read for this note; check the Vault value before changing it.
