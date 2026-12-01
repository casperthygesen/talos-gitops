- You cannot reach the cluster and cannot decrypt `*.enc.yaml` (no age key). Validate offline with the tools from `mise.toml`:
  `flux-schema validate`, `kustomize build`, `kubeconform`, `yamllint`, `hadolint`, `actionlint`, `shellcheck` (see `scripts/validate.sh`
  and `.github/workflows/validate.yaml` for what CI checks).
- Follow `.github/PULL_REQUEST_TEMPLATE.md` (Summary, Validation, Rollout and rollback, Checklist). Application manifests under
  `k8s/apps/` use kind-based filenames, one resource kind per file; Secrets must be SOPS-encrypted.
- The PR title must follow Conventional Commits (`type(scope): summary`).
