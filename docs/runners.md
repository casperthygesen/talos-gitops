# Runners and `runs-on`

Jobs of this repository run on the ARC scale sets in `arc-runners-system` or on GitHub-hosted runners. Two labels are shared with GitHub-hosted runners, so GitHub assigns a job with one of them to either pool:

- `ubuntu-latest` is carried by `arc-scan-talos-gitops`. Those runners have dind and privileges, so every job with this label can build, and none lands on a runner that cannot.
- `ubuntu-slim` is carried by `arc-light-talos-gitops`, for jobs that need neither Docker nor podman.

The repository variable `HOSTED_RUNNERS` selects the pool:

| `HOSTED_RUNNERS` | `ubuntu-latest` jobs | `ubuntu-slim` jobs | Zot jobs | `e2e-test` |
|---|---|---|---|---|
| unset or `both` | hosted or `arc-scan-talos-gitops` | hosted or `arc-light-talos-gitops` | `arc-light-talos-gitops` | hosted (`ubuntu-22.04`) or `arc-e2e-talos-gitops` |
| `true` | `ubuntu-24.04` (hosted only) | `ubuntu-24.04` | `ubuntu-24.04` | `ubuntu-24.04` |
| `false` | `arc-scan-talos-gitops` | `arc-light-talos-gitops` | `arc-light-talos-gitops` | `arc-e2e-talos-gitops` |

- Zot jobs use the in-cluster zot and stay on the cluster unless `HOSTED_RUNNERS=true`: `render-manifests`, the release image scan and the Trivy DB update. Reusable workflows that take `hosted_runners` treat it as `HOSTED_RUNNERS=true`.
- `arc-e2e-talos-gitops` carries `ubuntu-22.04`. The kind e2e job uses the in-cluster zot and cache server and the runner pod network only when `runner.environment` is `self-hosted`; on a hosted runner it takes the upstream registries.
- `ubuntu-24.04` is a hosted-only label that no scale set carries.
- `arc-scan-talos-gitops` runs at most 4 runners at 40 Gi `lvm-fast` each, shared by the builds and by every `ubuntu-latest` job it picks up.
- Fork PRs are disabled for the repository, so the jobs have no fork guard.
- The `arc-*` labels are listed in `.github/actionlint.yaml`.
- Sizes and volumes: `docs/storage.md`. Privileges: `docs/security.md`.
