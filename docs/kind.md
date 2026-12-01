# A local cluster with Flux (kind)

`make kind-up` creates a single-node kind cluster and lets Flux bring the homelab cluster up in it, the way it runs on Talos.
`make kind-verify` waits for Flux and checks the result. The e2e workflow (`.github/workflows/e2e.yaml`) runs the same scripts.

```sh
git push                  # Flux reads your branch from GitHub, not your working tree
make kind-up
make kind-verify
export KUBECONFIG=$PWD/.kind/kubeconfig
make kind-down
```

`k8s/clusters/kind` is `k8s/clusters/homelab` plus patches; the comments in its `kustomization.yaml` say what each one changes and why.
`k8s/clusters/kind-ci` adds what only the ARC runner of the e2e has (the cluster's zot).

## Runtime

Rootful podman through `sudo` (`KIND_RUNTIME=podman`, the default), or `KIND_RUNTIME=docker`. Rootless podman does not work: Cilium
cannot mount bpffs in a rootless user namespace. The e2e uses Docker.

## Limits

- Flux reads Git: push before `make kind-up`, and push again to try a change (it syncs every hour, or
  `flux reconcile source git flux-system`).
- One node, so no HA behaviour and no node drains. The cluster is disposable.
- A PVC that names `lvm-fast` or `lvm-bulk` stays Pending: OpenEBS is suspended and kind has no such StorageClass.
