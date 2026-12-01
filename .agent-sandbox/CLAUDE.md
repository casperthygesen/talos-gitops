- Cluster: `KUBECONFIG` points at a read-only, short-lived kubeconfig (it reads what the in-cluster Claude reads; no Secrets,
  no exec, no writes). It is unset when the host skipped the cluster (`AGENT_SANDBOX_NO_CLUSTER=1`); then you are
  offline-only. You cannot decrypt `*.enc.yaml` (no age key). Validate manifests offline with the tools from
  `mise.toml`: `flux-schema validate`, `kustomize build`, `kubeconform`, `yamllint`, `hadolint`, `actionlint`, `shellcheck` (see
  `scripts/validate.sh` and `.github/workflows/validate.yaml` for what CI checks).
- Follow `.github/PULL_REQUEST_TEMPLATE.md` (Summary, Validation, Rollout and rollback, Checklist). Application manifests under
  `k8s/apps/` use kind-based filenames, one resource kind per file; Secrets must be SOPS-encrypted.
- The PR title must follow Conventional Commits (`type(scope): summary`).
