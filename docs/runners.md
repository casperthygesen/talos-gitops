# Runners and `runs-on`

Jobs of this repository run on the ARC scale sets in `arc-runners-system` or on GitHub-hosted runners. A scale set is selected by its name, so the names never reuse a GitHub-hosted label such as `ubuntu-latest`.

| Role | Scale set (label) | Repository variable | Privileges |
|---|---|---|---|
| Lint, render, sync, Trivy DB update, publish | `arc-light-talos-gitops` | `RUNNER_LIGHT` | none |
| Trivy scans, govulncheck, image builds | `arc-scan-talos-gitops` | `RUNNER_SCAN` | privileged, dind sidecar |
| kind e2e | `arc-e2e-talos-gitops` | none | privileged, dind sidecar |

- Cluster jobs use `runs-on: ${{ vars.RUNNER_LIGHT || 'arc-light-talos-gitops' }}` (or `RUNNER_SCAN`). The variable is normally unset.
- To run a role on GitHub-hosted runners while the cluster is unavailable, set its variable to `ubuntu-latest`. Delete the variable to go back.
- Jobs that need only a plain Ubuntu machine (`pr-title`, `renovate`, the `validate` lint jobs) stay on `ubuntu-slim` or `ubuntu-latest`.
- Reusable workflows that take `hosted_runners` also fall back to `ubuntu-latest` when it is true.
- Fork PRs are disabled for the repository, so the jobs have no fork guard.
- The `arc-*` labels are listed in `.github/actionlint.yaml`.
- Sizes and volumes: `docs/storage.md`. Privileges: `docs/security.md`.
