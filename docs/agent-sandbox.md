# Agent sandbox

Claude can work on this repository unattended in a microVM, with [agent-sandbox](https://github.com/casperthygesen/agent-sandbox).
This repository's part is `.agent-sandbox/` (the GitHub App to mint the token from, the allowed hosts, notes for Claude). Two
optional files go in `~/.local/share/agent-sandbox/files/talos-gitops/` on your machine; the agent can read whatever is there.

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

## Commit signing

Use a dedicated GitHub account for Claude, so a leaked key only signs as that account:

```bash
d=~/.local/share/agent-sandbox/files/talos-gitops
ssh-keygen -t ed25519 -N '' -C claude -f $d/signing-key
echo 'Claude Bot <bot@example.com>' > $d/git-identity    # that account's verified email
```

Add `signing-key.pub` to the account under *Settings, SSH and GPG keys* as a **signing** key, then delete `signing-key.pub` from the
directory. Commits then show *Verified*. The branch rules here do not require signed commits; this is for attribution.
