# Runners and `runs-on`

Jobs of this repository run on the ARC scale sets in `arc-runners-system` or on GitHub-hosted runners. A scale set is selected by its name, so cluster jobs select them by name; only the light set also carries the shared labels `ubuntu-latest` and `ubuntu-slim`.

| Role | Where it runs | Repository variable |
|---|---|---|
| Jobs without cluster dependencies (image checks, chart sync, `scan-debug`) and trivial jobs (`pr-title`, `renovate`, `validate`) | either pool: label `ubuntu-latest` or `ubuntu-slim`, carried by both GitHub-hosted runners and `arc-light-talos-gitops` | `RUNNER_SHARED` |
| Jobs that use the in-cluster zot (render, release image build, Trivy DB update) | `arc-light-talos-gitops` | `RUNNER_LIGHT` |
| Trivy scans, govulncheck, image builds (privileged, dind sidecar) | `arc-scan-talos-gitops` | `RUNNER_SCAN` |
| kind e2e (privileged, dind sidecar) | `arc-e2e-talos-gitops` | none |

- Either-pool jobs use `runs-on: ${{ vars.RUNNER_SHARED || 'ubuntu-latest' }}`; GitHub assigns them to whichever pool has a free runner. Set `RUNNER_SHARED` to `arc-light-talos-gitops` to pin them to the cluster or to `ubuntu-24.04` to pin them to GitHub-hosted runners.
- Cluster jobs use `runs-on: ${{ vars.RUNNER_LIGHT || 'arc-light-talos-gitops' }}` (or `RUNNER_SCAN`). Set the variable to `ubuntu-latest` to run that role on GitHub-hosted runners while the cluster is unavailable. Delete the variable to go back.
- Reusable workflows that take `hosted_runners` run on `ubuntu-latest` when it is true.
- Fork PRs are disabled for the repository, so the jobs have no fork guard.
- The `arc-*` labels are listed in `.github/actionlint.yaml`.
- Sizes and volumes: `docs/storage.md`. Privileges: `docs/security.md`.
