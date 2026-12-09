# Replace the data volume of a Garage node

For the Garage clusters that run as a StatefulSet with `replication_factor = 3` on three nodes and are managed by Flux (`k8s/apps/juicefs-system/garage/`). It replaces one node's **data** volume (the blocks) and keeps its **meta** volume (the node's identity and tables). One node at a time, with the other two serving, so the cluster stays available and every block keeps at least two other copies.

Not for: losing a meta volume (see "Recovering from failures" in the Garage documentation, scenarios 2 and 3), removing a node from the layout, or changing the replication factor.

Placeholders: `NS` namespace, `N` ordinal of the node (`garage-N`), `STS` the StatefulSet (`garage`).

## How it works (why the steps are in this order)

- A StatefulSet creates a missing claim from its `volumeClaimTemplates` and never changes one. Those templates are immutable, so the real class and size of each data claim are declared in `pvc.yaml`, applied by Flux. A claim deleted while the StatefulSet exists is recreated from the template within milliseconds, before Flux can apply `pvc.yaml`: it comes back with the template's class and size. Only a claim created while the StatefulSet does not exist has the `pvc.yaml` values.
- A claim's `storageClassName` is immutable. A live claim that differs from `pvc.yaml` makes the dry-run of the whole Flux Kustomization fail, so nothing else in the namespace is applied until the claim is replaced.
- Garage stores a random marker for each data directory in the metadata directory (`data_layout`) and in the data directory (`garage-marker`). On an empty data directory whose `data_layout` still holds a marker it stops with `Could not find expected marker file garage-marker`. The init container `reset-data-layout` (`helm-release.yaml`) removes `data_layout` only when the data directory is empty; Garage then writes a new marker and the node rejoins with the same node ID.
- An init container only runs for a Pod created from the current template. A crash-looping container restarts inside the same Pod. With `OrderedReady` and `maxUnavailable: 1`, an unavailable Pod in the range counts toward the limit, so the StatefulSet does not roll the others while a Pod is NotReady. A Pod that must pick up a new template is deleted (its claims stay).
- Writes need a quorum of two of three nodes (`consistency_mode = "consistent"`). With one node down both reads and writes continue; with two down they stop.

## Garage CLI

The Garage image has no shell and the pods allow no `exec`, so the CLI runs as Jobs (`k8s/apps/juicefs-system/garage-cli.yaml`). Start `garage-status` (read-only) or `garage-repair-blocks` from the Run jobs page, or copy a suspended CronJob for another command or cluster (`args`, `GARAGE_HOST`). The result is in the Job's log: `kubectl logs -n NS job/<job>`.

## Gates: stop if any is false

Run all of them, for the target cluster, immediately before step 1.

1. Three nodes are connected and healthy, and nothing is resyncing:
   `cluster_connected_nodes == 3`, `cluster_healthy == 1`, `block_resync_queue_length == 0` and `block_resync_errored_blocks == 0` for every pod of the namespace (VictoriaMetrics, `vmsingle-vm.victoria-metrics-system.svc.cluster.local:8428`). Also the output of the `garage-status` job shows three nodes without `??` (see "Garage CLI").
2. All three Pods are `Running` and Ready: `kubectl get pods -n NS -l app.kubernetes.io/name=garage`.
3. No other data or meta volume of the cluster is being deleted or replaced: `kubectl get pv | grep NS/` shows no `Terminating` for the other two nodes, and no other node is in this procedure.
4. The Flux Kustomization of the namespace is `Ready=True`: `kubectl get kustomization -n flux-system`.
5. The StatefulSet already has the init container, and every Pod runs from the current template: `kubectl get sts STS -n NS -o jsonpath='{.spec.template.spec.initContainers[*].name}'` prints `reset-data-layout`, and `kubectl get sts STS -n NS` shows all replicas updated. If the template was just changed, wait for the rolling update to finish while all nodes are healthy; do not start while it rolls.
6. `pvc.yaml` declares the claim you want (`storageClassName`, `storage`) for `data-garage-N`, and the volume group of the target class has room on a node where `garage-N` may run (`lvm_vg_free_size_bytes`). The pods are spread by a required anti-affinity on the hostname, so `garage-N` goes to a node without another Garage Pod.
7. The data in the cluster survives on the other two nodes. Garage holds all blocks on all three nodes (`replication_factor = 3`, three nodes); check `kubelet_volume_stats_used_bytes` of the other two `data-garage-*` claims is the same order as the node you replace. This filesystem holds caches and has no backup.

## Procedure

### A. The existing claim is correct (class and size as in `pvc.yaml`), only the Pod is broken

1. Delete only the Pod: `kubectl delete pod garage-N -n NS`. The StatefulSet recreates it from the current template, the init container runs, the claims are kept.
2. Go to "Verify".

### B. The claim must be replaced (wrong class, wrong size that cannot be expanded, lost volume)

If only the size is too small and the class matches `pvc.yaml`, do not replace the claim: raise `storage` in `pvc.yaml`; the storage class expands it online (class `allowVolumeExpansion: true`) and no Pod is touched.

1. Remove the competing creator, keeping the Pods: `kubectl delete sts STS -n NS --cascade=orphan`. Pods keep running, nothing is restarted. Keep the time until step 4 short: while the StatefulSet is absent nothing recreates a Pod that dies.
2. Delete the claim of node N and its Pod, in this order: `kubectl delete pvc data-garage-N -n NS --wait=false`, then `kubectl delete pod garage-N -n NS`. Keep `meta-garage-N`. With no StatefulSet, nothing recreates the claim. Node N is now down; the other two serve (gate 1 held).
3. Confirm the cluster is still serving: `cluster_connected_nodes == 2`, JuiceFS clients and the other two nodes unchanged. If it is not, stop and go to "Abort".
4. Let Flux recreate everything from Git. Reconcile the Flux Kustomization of the namespace (`flux reconcile kustomization … --with-source`): it applies `pvc.yaml`, a new `data-garage-N` with the declared class and size. Then force the HelmRelease: `flux reconcile helmrelease STS -n NS --force` (annotations `reconcile.fluxcd.io/requestedAt` and `forceAt`). Without drift detection (`spec.driftDetection` unset), a HelmRelease whose release is in sync does nothing, so a plain reconcile does not recreate a deleted StatefulSet; a forced upgrade does, because Helm creates a resource of the release that is missing in the cluster. The new StatefulSet adopts the running Pods and starts `garage-N` with the claim.
5. Go to "Verify".

## Verify

1. `garage-N` is `Running` and Ready. The log shows no marker error: `kubectl logs -n NS garage-N`.
2. The claim has the declared class and size: `kubectl get pvc data-garage-N -n NS`.
3. Three nodes connected, `cluster_healthy == 1`.
4. Re-synchronise the blocks onto the new volume (Garage documentation, "Recovering from failures", scenario 1): start the `garage-repair-blocks` job (see "Garage CLI").
5. Wait until `block_resync_queue_length == 0` and `block_resync_errored_blocks == 0` for every pod, and `kubelet_volume_stats_used_bytes` of `data-garage-N` is close to the other two. About 31 GiB of blocks were copied in the case this was written for; plan for tens of minutes.
6. Only then start the next node (go back to the gates).

## Abort

- Before step B2: nothing was deleted; if the StatefulSet was removed, let Flux restore it (reconcile the HelmRelease) and stop.
- After step B2, node N fails to start and the other two are healthy: the cluster keeps serving on two nodes with all data. Do not touch the other nodes, do not delete `meta-garage-N`, and fix node N (logs, claim, volume group). A second node going down loses the quorum: writes stop until one is back; do not delete anything else.
- Never recover by creating `garage-marker` by hand: Garage compares its content with the value in `data_layout`, so an empty or invented file fails with `Mismatched content`.

## Do not

- Delete a claim while the StatefulSet exists and expect the `pvc.yaml` values (see "How it works").
- Replace two data volumes at once, or start while a resync is running.
- Delete `meta-garage-N`, or remove a node from the layout, to fix a data volume.
- Put `kustomize.toolkit.fluxcd.io/force: enabled` on a data claim: Flux would delete a claim that holds data whenever it differs from Git.
- Change `volumeClaimTemplates` values in the HelmRelease to change a live claim: they are immutable.

## Not verified

For the reviewer. These are assumptions, not observed behaviour on this cluster:

- That the new StatefulSet adopts the orphaned Pods and their ControllerRevisions (the controller adopts orphans that match its selector, `stateful_set.go`). Not tried on this cluster.
- That the `garage-cli` Jobs work as written (node ID from the admin API, `garage -h <id>@<host>:3901`, `repair -a --yes blocks` syntax of v2.6.0). They were not run.
- That Garage resynchronises into the new empty data directory on its own after the node rejoins, and the time it takes.
- That JuiceFS clients see no errors while one Garage node is down (writes need two of three nodes).
- Whether metadata snapshots (`metadata_auto_snapshot_interval`) are enabled in this cluster's `garage.toml`; they are not needed for this procedure, which never touches a meta volume.
