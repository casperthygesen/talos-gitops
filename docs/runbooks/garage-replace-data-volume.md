# Replace the data volume of a Garage node

For a Garage cluster run as a StatefulSet (`replication_factor = 3`, three nodes) and managed by Flux (`k8s/apps/juicefs-system/garage/`). Replaces one node's **data** volume and keeps its **meta** volume (node identity). One node at a time; the other two serve, so there is no downtime and every block keeps two other copies.

Not for: a lost meta volume (Garage docs, "Recovering from failures", scenarios 2 and 3), removing a node, or changing the replication factor.

`NS` namespace, `N` node ordinal (`garage-N`), `STS` the StatefulSet.

## Why this order

- A StatefulSet recreates a deleted claim from its immutable `volumeClaimTemplates` within milliseconds, before Flux applies `pvc.yaml`: the claim comes back with the template's class and size. Only a claim created while the StatefulSet is absent gets the `pvc.yaml` values.
- A live claim that differs from `pvc.yaml` (`storageClassName` is immutable) fails the dry-run of the whole Flux Kustomization, so nothing else in the namespace applies.
- Garage stops on an empty data directory whose marker is still in the meta directory (`data_layout`). The init container `reset-data-layout` removes `data_layout` only when the data directory is empty; the node then rejoins with the same ID.
- The init container runs only in a Pod created from the current template. A crash-looping container restarts inside its Pod, so delete the Pod.
- Writes need two of three nodes: one node down is fine, two down stops writes.

Sources:
- [Recovering from failures](https://garagehq.deuxfleurs.fr/documentation/operations/recovering/), scenario 1: new empty data directory, restart, `garage repair -a --yes blocks`, progress in `garage stats -a`.
- [Deploying on Kubernetes](https://garagehq.deuxfleurs.fr/documentation/cookbook/kubernetes/), "Increase PVC size on running Garage instances": `kubectl delete sts --cascade=orphan`, then a Helm upgrade; the new StatefulSet takes over the running Pods.
- The marker check ([`check_markers` in `src/block/layout.rs`](https://git.deuxfleurs.fr/Deuxfleurs/garage/src/branch/main/src/block/layout.rs)) and its removal of `data_layout` are not in the documentation.
- Kubernetes: [StatefulSet rolling updates](https://kubernetes.io/docs/concepts/workloads/controllers/statefulset/#rolling-updates); Flux: [HelmRelease drift detection](https://fluxcd.io/flux/components/helm/helmreleases/#drift-detection) and [forcing a release](https://fluxcd.io/flux/components/helm/helmreleases/#forcing-a-release).

## Gates (stop if any is false)

The target node N may be unhealthy (broken Pod, wrong claim); every other item must hold for the other two nodes.

1. Connected nodes: all three, or two when node N is already down (`cluster_connected_nodes`); `cluster_healthy == 1` apart from node N, `block_resync_queue_length == 0`, `block_resync_errored_blocks == 0` on every pod (VictoriaMetrics), and the Garage page shows three nodes.
2. The Pods of the other two nodes are Ready; no other Garage volume Terminating or being replaced.
3. The Flux Kustomization of the namespace is Ready, or fails only on the immutable-field error of `data-garage-N` (check its message; there must be no other error).
4. The StatefulSet has the init container (`kubectl get sts STS -n NS -o jsonpath='{.spec.template.spec.initContainers[*].name}'`) and the Pods of the other two nodes run that template.
5. `pvc.yaml` declares the wanted class and size for `data-garage-N`, and that volume group has room (`lvm_vg_free_size_bytes`) on the node of the retained `meta-garage-N` volume (`kubectl get pv <meta PV> -o jsonpath='{.spec.nodeAffinity}'`): local LVM volumes pin `garage-N` to that node, so space elsewhere does not help.
6. The other two nodes hold the data (`kubelet_volume_stats_used_bytes` similar). There is no backup.

## Procedure

**A. The claim is correct, only the Pod is broken:** `kubectl delete pod garage-N -n NS`, then Verify.

**B. The claim must be replaced** (wrong class, or lost volume). If only the size is too small, raise `storage` in `pvc.yaml` instead; it expands online.

1. `kubectl delete sts STS -n NS --cascade=orphan` (Pods keep running; keep the window short, nothing recreates a Pod that dies).
2. `kubectl delete pvc data-garage-N -n NS --wait=false`, then `kubectl delete pod garage-N -n NS`. Keep `meta-garage-N`.
3. Check `cluster_connected_nodes == 2`. If not, Abort.
4. Reconcile the Flux Kustomization (applies the new claim from `pvc.yaml`), then `flux reconcile helmrelease STS -n NS --force`. Without drift detection a plain reconcile does not recreate the StatefulSet; the forced upgrade does. The new StatefulSet adopts the running Pods and starts `garage-N`.

## Verify

1. `garage-N` is Ready and its log has no marker error; the claim has the declared class and size.
2. Three nodes connected, `cluster_healthy == 1`.
3. Start the `garage-repair-blocks` job from the Run jobs page (`k8s/apps/juicefs-system/garage-repair/`). It calls `LaunchRepairOperation` (`blocks`, all nodes) on the admin API with a token that has no other scope; its log lists the nodes that started the repair (`kubectl logs -n NS job/<job>`).
4. Wait for `block_resync_queue_length == 0` and `block_resync_errored_blocks == 0`, and for the used bytes of `data-garage-N` to match the others (about 31 GiB took tens of minutes). Only then do the next node.

The Garage page (`k8s/apps/cockpit-pages-system/garage/`, linked from the cockpit) shows the checks of steps 2 and 4 and the progress of the repair.

## Abort

- Before B2 nothing was deleted: restore the StatefulSet with `flux reconcile helmrelease STS -n NS --force` and confirm `kubectl get sts STS -n NS` shows it with all Pods adopted, then stop.
- After B2, if node N does not start, the other two keep serving with all data. Touch nothing else, never delete `meta-garage-N`, fix node N (logs, claim, volume group). A second node down stops writes.
- Never create `garage-marker` by hand: its content must equal the value in `data_layout`.

## Do not

- Delete a claim while the StatefulSet exists and expect the `pvc.yaml` values.
- Replace two volumes at once or start during a resync.
- Put `kustomize.toolkit.fluxcd.io/force: enabled` on a data claim, or edit `volumeClaimTemplates` to change a live claim.

## Not verified

- That the new StatefulSet adopts the orphaned Pods and ControllerRevisions, and that the forced Helm upgrade succeeds while `garage-N` is NotReady. Not tried on this cluster.
- That the repair job runs against Garage v2.6.0: the request was tried against a stand-in server only, and the success check assumes the answer has `"error":{}` when every node started the repair. Also that JuiceFS sees no errors with one node down.
