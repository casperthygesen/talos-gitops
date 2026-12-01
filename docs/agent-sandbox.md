# Agent sandbox

Claude can work on this repository unattended in a microVM, with [agent-sandbox](https://github.com/casperthygesen/agent-sandbox).
This repository's part is `.agent-sandbox/` (the GitHub App to mint the token from, the allowed hosts, notes for Claude). An
optional kubeconfig goes in `~/.local/share/agent-sandbox/files/talos-gitops/` on your machine; the agent can read it.

## Read-only kubectl

`kubeconfig` is a short-lived token for the Omni group `claude-sandbox`. `k8s/apps/claude-system/rbac.yaml` binds that group to the
roles the in-cluster Claude has: the built-in `view` (no Secrets) and `claude-extra-view`. Write it before starting the sandbox:

```bash
omnictl kubeconfig --service-account -c homeserver --user claude-sandbox --groups claude-sandbox --ttl 8h --force --merge=false \
  ~/.local/share/agent-sandbox/files/talos-gitops/kubeconfig
```

Omni does not tie such a token to its Reader role: without `--groups` the group is `system:masters`, cluster-admin. Check the
token before you start, both must answer `no`:

```bash
kubectl --kubeconfig ~/.local/share/agent-sandbox/files/talos-gitops/kubeconfig auth can-i get secrets -A
kubectl --kubeconfig ~/.local/share/agent-sandbox/files/talos-gitops/kubeconfig auth can-i '*' '*' -A
```

The token is static and cannot be revoked before it expires, so keep the TTL short.

## Signed commits

Nothing to supply: Claude publishes with `push-signed`, which recreates its commits through the GitHub API with the same App token
that is minted from `claude-github-app.enc.yaml`, so GitHub signs them as the App's bot (*Verified*). The `main-protection` ruleset
does not require signed commits; add a "Require signed commits" rule for other branches if you want plain `git push` refused.
