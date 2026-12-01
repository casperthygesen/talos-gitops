# A local cluster with Flux (kind)

`make kind-up` creates a single-node kind cluster and lets Flux bring the homelab cluster up in it, the way it runs on Talos: Cilium
is installed once, and Flux takes it and CoreDNS over. `make kind-verify` waits for Flux and checks the result. The e2e workflow
(`.github/workflows/e2e.yaml`) runs the same scripts, so a local run and CI cannot drift apart. Tracked in #1683.

```sh
git push                  # Flux reads your branch from GitHub (the FluxInstance's sync URL), not your working tree
make kind-up              # about as long as the e2e: image pulls dominate
make kind-verify
export KUBECONFIG=$PWD/.kind/kubeconfig
make kind-down
```

## What runs

`k8s/clusters/kind` is the cluster directory of `k8s/clusters/homelab` with patches: the manifests under `k8s/` are the ones the
cluster runs. Read the patches in `k8s/clusters/kind/kustomization.yaml`, they are the whole difference:

- **No SOPS key**: `decryption` is removed from every Kustomization and the Secrets that exist only encrypted are dropped.
- **Cilium and CoreDNS** run as HelmReleases, adopted from the bootstrap install (`readme.md`) and kubeadm's CoreDNS (`docs/coredns.md`),
  as on the real cluster. Values that depend on the node's network are patched: the API server address (`${KIND_API_HOST}`, from
  the `kind-vars` ConfigMap that `up.sh` creates), the pod CIDR, the CoreDNS ClusterIP (`10.201.0.10`), the policy mode.
- **The controllers, bootstrap, post and post-workloads** run their HelmReleases as they are; the other infra Kustomizations apply
  their manifests with the HelmReleases suspended. Add a Kustomization to the `kind.homelab/helm: active` patch to run its releases.
- **The apps tier and the Kustomizations that need Kyverno** are suspended; `verify.sh` runs a server-side dry-run of the apps.

`k8s/clusters/kind-ci` is `kind` for the ARC runner of the e2e: the charts come through the cluster's zot
(`cluster-vars.env`), and the CoreDNS HelmRelease gets a `hosts` entry for it. A laptop has no zot, so that part is not in `kind`.

## Runtime

Podman, rootful through `sudo` (`KIND_RUNTIME=podman`, the default); `KIND_RUNTIME=docker` for Docker. Rootless podman does not work:
Cilium cannot mount bpffs in a rootless user namespace. The e2e uses Docker.

## Limits

- Flux reads Git, not the working tree: push before `make kind-up`, and push again to try a change (Flux syncs every hour, or
  `flux reconcile source git flux-system`).
- One node: no HA behaviour, no node drains.
- The cluster is disposable; there is no persistence. The OpenEBS StorageClasses (`lvm-fast`, `lvm-bulk`) are not set up yet, so a PVC that names one stays Pending (planned in #1683).
