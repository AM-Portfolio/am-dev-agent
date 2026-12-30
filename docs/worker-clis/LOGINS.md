# Sign in the coding CLIs (dev)

One login pod per CLI. Replace any older single pod with them (the login volume is kept):

```powershell
kubectl --kubeconfig $HOME/.asrax/kubeconfig.dev delete -n am-apps-dev --ignore-not-found deploy/am-dev-agent-cli-worker deploy/am-dev-agent-cli-worker-claude-codex-antigravity-cursor && kubectl --kubeconfig $HOME/.asrax/kubeconfig.dev apply -f F:/am-repos/am-repos/am-dev-agent-wt-worker-names/docs/worker-clis/cli-login-pod.yaml
```

`kubectl exec` fails here with `Upgrade request required`, so sign in through the Kind node. Claude Code is already signed in.

```powershell
docker exec -it am-dev-apps-control-plane sh -c 'crictl exec -it $(crictl ps -q --name cli-codex) codex login --device-auth'
```

```powershell
docker exec -it am-dev-apps-control-plane sh -c 'crictl exec -it $(crictl ps -q --name cli-antigravity) agy login --no-browser'
```

```powershell
docker exec -it am-dev-apps-control-plane sh -c 'crictl exec -it $(crictl ps -q --name cli-cursor) env NO_OPEN_BROWSER=1 cursor-agent login'
```

A dev run cannot select Cursor until the API is updated. All logins are on one volume that every run mounts, so use accounts made for this.

Antigravity runs use `agy`. Check it with `agy login --status` in the same pod.
