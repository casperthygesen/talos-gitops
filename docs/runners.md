# Runners and `runs-on`

Jobs of this repository run on the ARC scale sets in `arc-runners-system` or on GitHub-hosted runners. A scale set is selected by its name, so cluster jobs select them by name; only the light set also carries the shared labels `ubuntu-latest` and `ubuntu-slim`.

| Role | Where it runs |
|---|---|
| Jobs without cluster dependencies (image checks, chart sync, `scan-debug`) and trivial jobs (`pr-title`, `renovate`, `validate`) | either pool: label `ubuntu-latest` or `ubuntu-slim`, carried by both GitHub-hosted runners and `arc-light-talos-gitops` |
| Jobs that use the in-cluster zot (render, release image build, Trivy DB update) | `arc-light-talos-gitops` |
| Trivy scans, govulncheck, image builds (privileged, dind sidecar) | `arc-scan-talos-gitops` |
| kind e2e (privileged, dind sidecar) | `arc-e2e-talos-gitops` |

- The repository variable `HOSTED_RUNNERS` is a boolean. Set it to `true` to move every cluster job to GitHub-hosted runners (`ubuntu-latest`) and the either-pool jobs to `ubuntu-24.04`, which only GitHub hosts. Delete it or set it to `false` to go back. Use it while the cluster is unavailable.
- Reusable workflows that take `hosted_runners` run on `ubuntu-latest` when it is true.
- Fork PRs are disabled for the repository, so the jobs have no fork guard.
- The `arc-*` labels are listed in `.github/actionlint.yaml`.
- Sizes and volumes: `docs/storage.md`. Privileges: `docs/security.md`.
