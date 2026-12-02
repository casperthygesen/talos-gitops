# Runners and `runs-on`

Jobs of this repository run on the ARC scale sets in `arc-runners-system` or on GitHub-hosted runners. A scale set is selected by its name, so cluster jobs select them by name; only the light set also carries the shared labels `ubuntu-latest` and `ubuntu-slim`.

The repository variable `HOSTED_RUNNERS` selects the pool:

| `HOSTED_RUNNERS` | Shared jobs | Cluster-bound jobs |
|---|---|---|
| unset or `both` | `ubuntu-latest` or `ubuntu-slim`: GitHub-hosted or `arc-light-talos-gitops`, whichever GitHub assigns | the cluster scale set |
| `true` | `ubuntu-24.04` (GitHub-hosted only) | `ubuntu-24.04` |
| `false` | `arc-light-talos-gitops` (cluster only) | the cluster scale set |

- Shared jobs are the ones a light runner can run: `validate`, `pr-title`, `renovate`, the `changes` and lint jobs, `images` scans, chart sync, `scan-debug`, `publish-manifests`, `update-kubevirt-operators`, `build-patched-images/plan`.
- Cluster-bound jobs need more than a light runner has: `arc-light-talos-gitops` for the jobs that use the in-cluster zot (render, release image scan, Trivy DB update), `arc-scan-talos-gitops` for builds and scans (privileged, dind sidecar). Reusable workflows that take `hosted_runners` treat it as `HOSTED_RUNNERS=true`.
- `arc-e2e-talos-gitops` (kind e2e) always runs on the cluster.
- `ubuntu-slim` jobs run on `ubuntu-24.04` when `HOSTED_RUNNERS=true`, because `ubuntu-slim` is also carried by the light set.
- Fork PRs are disabled for the repository, so the jobs have no fork guard.
- The `arc-*` labels are listed in `.github/actionlint.yaml`.
- Sizes and volumes: `docs/storage.md`. Privileges: `docs/security.md`.
