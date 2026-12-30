# Login-pod image

The worker image plus [amctl](../../../amctl), so a login pod can run `am ai sync` and fill the shared CLI home (skills, rules, agents,
dev MCP hub entry). The login pods are in `deploy/dev-cli-worker.yaml`; they only sleep after the sync so the owner can sign each CLI in.

`Dockerfile` here is a copy of `deploy/cli-setup.Dockerfile`. The original stays; `tests/shared/test_deploy_layout.py` fails if the two differ.

## Build (dev, from the laptop)

The build context is the **amctl** repo, not this one:

```
docker build -f deploy/cli-login/Dockerfile --build-arg BASE=<worker image> -t ghcr.io/am-portfolio/am-dev-agent/am-dev-agent-cli:<tag> ../amctl
```

`deploy/dev-cli-worker.yaml` names the tag `local-amctl-rules`, a laptop tag. Nothing here changes a running pod: to use a new image,
edit the tag there and re-apply through amctl (a login pod holds the sign-ins on its volume, which a restart keeps).
