# A local cluster with Flux (kind)

`make kind-up` creates a single-node kind cluster and lets Flux bring the homelab cluster up in it, the way it runs on Talos.
`make kind-verify` waits for Flux and checks the result in stages (`scripts/kind/verify.sh <stage>` runs one; the head of the script lists them). The e2e workflow (`.github/workflows/e2e.yaml`) runs the same scripts.

```sh
make kind-up              # Flux syncs your working tree, uncommitted changes included
make kind-verify
export KUBECONFIG=$PWD/.kind/kubeconfig
scripts/kind/push.sh      # after an edit under k8s/; then: flux reconcile source oci flux-system
make kind-down
```

`k8s/clusters/kind` is `k8s/clusters/homelab` plus patches; the comments in its `kustomization.yaml` say what each one changes and why.
`k8s/clusters/kind-ci` adds what only the private runner of the e2e has (the cluster's zot). `k8s/clusters/kind-hosted` is what a GitHub-hosted runner syncs: CoreDNS forwards to public resolvers, because the node of a hosted runner has no working resolver.

## Runtime

Rootful podman through `sudo` (`KIND_RUNTIME=podman`, the default), or `KIND_RUNTIME=docker`. Rootless podman does not work: Cilium
cannot mount bpffs in a rootless user namespace. The e2e uses Docker.

## Limits

- Flux does not read Git here. `up.sh` starts a `registry` container (`scripts/kind/versions.env`) (`kind-registry`), `scripts/kind/push.sh` pushes the `k8s/`
  directory of the working tree to it as an OCI artifact (`flux push artifact`), and the FluxInstance syncs that artifact every
  minute. Only the `main` workflow publishes an artifact to ghcr.io. Needs the `flux` CLI (`mise install`).
- The Receiver of `k8s/infra/flux-system` is never called (nothing publishes a package to the local registry), so Flux polls every minute.
- One node, so no HA behaviour and no node drains. The cluster is disposable.
- A PVC that names `lvm-fast` or `lvm-bulk` stays Pending: OpenEBS is suspended and kind has no such StorageClass.
