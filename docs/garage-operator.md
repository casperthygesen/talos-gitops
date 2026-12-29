# Garage operator (proposal)

Garage runs as three Helm-chart StatefulSets (`k8s/infra/registry-system/garage/`, `k8s/apps/garage-system/garage/`, `k8s/apps/juicefs-system/garage/`). Layout, bucket and key setup are scripts and Jobs, and a replaced node needs manual layout work. This page compares that with [`rajsinghtech/garage-operator`](https://github.com/rajsinghtech/garage-operator) and proposes how to try it. Nothing here is deployed.

## Problems of the chart setup

- Garage's `kubernetes_discovery` creates one `GarageNode` object (`garagenodes.deuxfleurs.fr`) per node id and never deletes it (Garage v2.6.0, `src/rpc/kubernetes.rs`). A pod with a new volume gets a new id and leaves its object, and every pod keeps dialling the old address. `k8s/infra/registry-system/garage/node-cleanup-cronjob.yaml` deletes the stale objects.
- A removed node never acknowledges a new layout version, so the old version stays in the layout history and the node still counts as a storage node (`cluster_storage_nodes` above `cluster_storage_nodes_ok`, `cluster_healthy` 0).
- Replacing a volume or a node is a runbook with `kubectl` and `garage` commands (`docs/runbooks/garage-replace-data-volume.md`), not a change in Git.

## What the operator offers

Read from its documentation (v0.9.10); its code was not read.

| Need | Operator |
|---|---|
| Peers find each other | The operator connects peers and writes the layout through the Admin API v2; `kubernetes_discovery` is optional and stays off, so there are no `GarageNode` objects of `deuxfleurs.fr`. |
| Node identity | `node_key` in the metadata volume is the identity. A new pod is never taken for the old node by name or ordinal; a replacement is fenced until the old role is handled. |
| Replace or remove a node | Annotations on `GarageNode` (`drain`, `cycle`, `skip-dead-nodes`) with gates on layout convergence and block repair. |
| Layout, buckets, keys | `GarageCluster`, `GarageNode`, `GarageBucket`, `GarageKey` resources instead of `configure.sh` and the key import. |
| Garage version | v2.0.0 or newer; defaults to the `dxflrs/garage:v2.6.0` digest used here. |

Requirements: cert-manager (webhook certificates), the admission and conversion webhooks, leader election, and a Garage admin token in a Secret.

## Risks

- One maintainer wrote most of it (about 314 of 560 commits; the rest are bots and a few contributors). A Garage maintainer wrote that upstream may list it as community-maintained; it is not official.
- Pre-1.0 (v0.9.x), with frequent releases; the API versions `v1beta1` and `v1beta2` are both served.
- It manages stock Garage pods and PVCs, so removing it leaves ordinary StatefulSets and volumes. Its `GarageNode` finalizers and the fencing mean removal needs a plan.
- Taking over a chart-managed cluster is not documented end to end. The documented route is a `GarageNode` with `storage.metadata.existingClaim`, `storage.data.existingClaim` and a pinned `nodeId`.
- The registry Garage holds every image of the cluster and has no backup. zot does not sync from the internet (`k8s/infra/registry-system/zot/README.md`), so a second cluster filled from scratch means re-running the mirror workflows.

## Plan

1. **Pilot.** The operator and a throwaway `GarageCluster` with three storage nodes in a test namespace. Check the webhooks and cert-manager, the Cilium policies (operator to the Admin API and RPC ports, API server to the webhook), the image and chart path through zot and its signature check, then a node replacement and a `skip-dead-nodes` run. Nothing in the pilot touches a live cluster.
2. **First real cluster.** The one that can be refilled: `juicefs-system` (runner caches) or `garage-system` (renovate, urlshare and fileserver buckets), by `existingClaim` and pinned `nodeId`, one node at a time, with the gates of `docs/runbooks/garage-replace-data-volume.md`.
3. **Registry.** Last, after the first cluster has run cleanly for a while.

Before step 2: read the operator's adoption code, confirm that it does not recreate or rebind a live claim, and write the abort path.

## Not verified

- That the operator takes over a running chart-managed node with `existingClaim`.
- That its signed image and chart pass the signature policy of this cluster.
- The Cilium and RBAC rules it needs here.
- That Garage v2.6.0 behaves with the operator's webhooks in this cluster.
