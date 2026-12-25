# Runners and `runs-on`

Jobs of this repository run on the runner VMs and the light ARC scale set in `arc-runners-system`, or on GitHub-hosted runners. The labels `arc-talos-gitops-build`, `arc-talos-gitops-e2e` and `arc-homeserver-bootc-build` are carried by the runner VMs (below); no scale set carries them any more. Two labels are shared with GitHub-hosted runners, so GitHub assigns a job with one of them to either pool:

- `ubuntu-latest` is carried by `arc-talos-gitops-build`, the label of `bootc-build-runner-vm`. Those runners have dockerd and privileges, so every job with this label can build, and none lands on a runner that cannot.
- `ubuntu-slim` is carried by `arc-talos-gitops-light`, for jobs that need neither Docker nor podman.

The repository variable `HOSTED_RUNNERS` selects the pool for every job that uses it (all except `flux-verify`, which runs on plain `ubuntu-latest`):

| `HOSTED_RUNNERS` | `ubuntu-latest` jobs | `ubuntu-slim` jobs | `e2e-test` |
|---|---|---|---|
| unset or `both` | hosted or `arc-talos-gitops-build` | hosted or `arc-talos-gitops-light` | hosted or the build VM (`ubuntu-latest`) |
| `true` | `ubuntu-26.04` (hosted only) | `ubuntu-26.04` | `ubuntu-26.04` |
| `false` | `arc-talos-gitops-build` | `arc-talos-gitops-light` | `arc-talos-gitops-e2e` (no runner) |

- `e2e-test` uses `ubuntu-latest` with `HOSTED_RUNNERS` unset or `both`, so it lands on a hosted runner or the build VM; with `false` it runs on `arc-talos-gitops-e2e` (the e2e VM only, 10 GiB, sized for the kind cluster, which the build VM is not). The e2e VM is halted, so such a job stays queued.
- `ubuntu-26.04` is a hosted-only label that no scale set carries.
- The in-cluster zot, the cache server and the runner pod network are used only when `runner.environment` is `self-hosted` (Trivy DB update, `render-manifests`, kind e2e); on a hosted runner the jobs take the upstream registries.
- Reusable workflows that take `hosted_runners` treat it as `HOSTED_RUNNERS=true`.
- `ubuntu-slim` jobs run on `ubuntu-26.04` when `HOSTED_RUNNERS=true`, because `ubuntu-slim` is also carried by the light set.
- `arc-talos-gitops-build` is the build VM's 2 runners, shared by the builds and by every `ubuntu-latest` job it picks up.
- The mirror workflows (`mirror-images`, `mirror-helmcharts`, `mirror-list` and `update-trivy-db-zot`) run on `arc-mirror`, the label of the mirror runners: scale set `arc-mirror-a` in the Talos VM (`k8s/clusters/homelab-runners/`) and a `github-runner-bootc` VM (`k8s/virtualmachines/bootc-mirror-runner-vm/`; it runs the `github-actions-runner` image from ghcr.io, with skopeo, jq and PyYAML); They always use it, whatever `HOSTED_RUNNERS` says (the hosted runners cannot reach zot on the LAN). Their egress is the name allowlist of the VM (`k8s/virtualmachines/talos-runner-vm/networkpolicy.yaml`) and they reach zot by `192.168.1.240:5000`, not by the cluster service. The Trivy scans of the mirror jobs download the databases from zot (`db-source: zot` in `.github/actions/trivy-scan`), which `update-trivy-db-zot.yaml` keeps current; they do not use the cache server of the cluster.
- `bootc-build` is the label of the privileged `github-runner-bootc` VM (`k8s/virtualmachines/bootc-build-runner-vm/`): 2 runners of the image `github-actions-runner-docker` with the cache server at `192.168.1.250:3000`. It is one of the VMs that replaced the DinD ARC sets (one VM per label, issue #2454); it also carries `arc-talos-gitops-build` and `ubuntu-latest`.
- `bootc-e2e` is the label of the second privileged VM (`k8s/virtualmachines/bootc-e2e-runner-vm/`): 1 runner at 10 GiB that also carries `arc-talos-gitops-e2e` and `ubuntu-latest`. It is halted, so it serves no job.
- `bootc-iso` is the label of the third privileged VM (`k8s/virtualmachines/bootc-iso-runner-vm/`): 1 runner at 8 GiB of the repository `github-runner-bootc` that also carries `arc-github-runner-bootc-iso`, the label of its ISO workflows.
- `bootc-homeserver` is the label of the fourth privileged VM (`k8s/virtualmachines/bootc-homeserver-runner-vm/`): 1 runner at 8 GiB of the repository `homeserver-bootc` that also carries `arc-homeserver-bootc-build`, the label of its image builds.
- `private-runners`, `privileged` and `private-build` are the labels of the VM `k8s/virtualmachines/bootc-private-runner-vm/`: 1 runner for `casperthygesen/secretcustomer-platform-gitops`. It serves no job of this repository.
- Fork PRs are disabled for the repository, so the jobs have no fork guard.
- The `arc-*` labels are listed in `.github/actionlint.yaml`.
- Sizes and volumes: `docs/storage.md`. Privileges: `docs/security.md`.
