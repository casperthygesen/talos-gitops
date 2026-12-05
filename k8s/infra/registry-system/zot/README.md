# zot registry

zot is the pull-through cache and CI registry of the cluster (`docs/registry-mirrors.md`). It runs as 2 replicas on different
nodes. The replicas hold no data: the images are in Garage and the metadata is in Valkey, both shared.

```mermaid
flowchart LR
    lb["zot-lb 192.168.1.240<br/>zot Service"] --> z0["zot-0"]
    lb --> z1["zot-1"]
    z0 & z1 -->|"S3, images"| garage["Garage x3<br/>replication factor 3"]
    z0 & z1 -->|"metadata"| valkey["ValkeyCluster zot<br/>3 shards x (primary + replica)"]
```

| Part | Where |
|---|---|
| zot (HelmRelease, config `zot.json`, Services) | here |
| `ui-proxy/`, nginx that terminates TLS for the Omni exposer (`zot` prefix) | here |
| Garage, the object store | `../garage/` |
| `ValkeyCluster/zot` | `../valkey/valkeycluster.yaml` |
| The Valkey operator | `k8s/infra/controllers/valkey-operator-system/` (must watch `registry-system`) |
| Secrets `garage-secrets`, `garage-s3-key` | External Secrets from `secret-store` (`zot-garage-*`) |
| Network policies | `../networkpolicy.yaml` |

## Things to know

- **Not zot's scale-out `cluster` mode, on purpose.** Both replicas serve every repository, so a node can be in maintenance
  without any repository becoming unavailable (cluster mode makes a down replica's repositories unavailable). A single replica
  would not survive a drain either, because its `lvm-fast` volume is pinned to a node.
- **Known race.** zot's store lock is per process, so two replicas updating the same repository at the same time can overwrite
  each other's `index.json` and lose a tag. In the cache repositories that is a later cache miss. A direct push to `pr/**` or
  `buildcache/**` has to be rerun. The ARC runners fall back to the origin registry if zot is unavailable.
- **`downloadDir`**: the sync extension needs a local staging directory with S3 storage. It is on the zot volume.
- **The Trivy databases are polled, not only pulled on demand.** On-demand sync makes the first client wait while zot fetches the
  whole artifact, and the client can give up first. `ghcr-cache/aquasecurity/trivy-db` (tag `2`) and `trivy-java-db` (tag `1`) are
  therefore also synced every hour (the entry with `pollInterval` in `zot.json`), so the CI Trivy DB jobs
  (`.github/workflows/update-trivy-db.yaml`) and the trivy-operator find them already local. Retries for that sync are the
  entry's `maxRetries`/`retryDelay`. Both replicas poll on their own, so the known race above can lose a tag; the on-demand entry
  then fetches it again at the next pull.
- **`http.writeTimeout` is `15m`, not zot's default `60s`.** It is an absolute deadline for writing a whole response, and Go's HTTP/2
  server answers it by resetting the stream, which a client sees as `stream error: stream ID n; INTERNAL_ERROR; received from peer`
  (zot logs `failed to copy data into http response: i/o timeout`). A large layer (the runner image has layers of 300-470 MB) or an
  on-demand manifest request that waits for a whole-image sync easily outlasts 60s for a client that reads slowly or pulls many
  layers at once, as Trivy does on the ARC runners, even when the blob is already in Garage. The slowest layer streams seen ran at about
  5 MB/s (2026-11-30), so 15m covers a layer of about 4.5 GB at that rate, roughly 9 times the largest layer seen (470 MB); raise it if
  a larger layer is cached. The cost is that a stalled client can hold its connection that long, and a hung Garage node keeps
  streams open that long (`idleTimeout` is fixed at 120s and only covers idle connections). `readTimeout` (also `60s`, the whole
  request including an upload body) is left alone: no failed push was seen.
- **The zot volume** is `20Gi` and only holds the root directory and the sync staging area. `volumeClaimTemplates` are immutable, so
  changing `pvc.storage` fails the Helm upgrade (`docs/helmrelease-conventions.md`): delete the StatefulSet's claims and recreate the release.
- **Valkey keys** start with the hash tag `{zot}` (`keyprefix` in `zot.json`). Do not remove the braces (see `valkeycluster.yaml`).
- **The `garage-layout` Job** assigns the nodes and creates the bucket and key. Delete it to run it again.

## Draining a node

`lvm-fast` volumes are pinned to their node, so a zot, Garage or Valkey pod evicted from a cordoned node stays `Pending` until the
node is back. A node can hold two Valkey pods, and the operator's PodDisruptionBudget allows one down at a time, so a normal
`kubectl drain` waits for a pod that cannot recover. Skip the eviction API for one node at a time:

```sh
kubectl drain <node> --ignore-daemonsets --delete-emptydir-data --disable-eviction
```

One node down is safe: zot keeps one replica, Garage keeps 2 of 3 nodes, and Valkey loses at most one primary, whose replica on
another node takes over. A primary hands over in its `preStop` hook, so clients see a few failed requests at most.

Before the next node, uncordon this one and wait for `kubectl -n registry-system get valkeycluster zot` to be `Ready` and for
`kubectl -n registry-system exec garage-0 -- /garage status` to show 3 nodes with an empty `ResyncQueue`.

## Changing it

- **Garage size**: keep the data claims in `garage/pvc.yaml` equal to `CAPACITY` in `garage/layout-job.yaml`, and within the
  free `lvm-bulk` space of the smallest node. Never change `persistence.data.size` in the HelmRelease: its PVC template is immutable
  (`docs/storage.md`). With replication factor 3 every node holds all the data, so the usable space is one node's size (150Gi).
- **Sizing basis**: zot does not export `zot_repo_storage_bytes` with S3 storage, so measure the Garage volumes:
  `kubelet_volume_stats_used_bytes{persistentvolumeclaim=~"data-garage-.*"}` (`PersistentVolumeAlmostFull` fires above 85%) and
  `garage_local_disk_avail`. Check them before changing sizes, and watch `lvm_vg_free_size_bytes` (`vg-fast`) per node: the zot volume
  (20Gi, `lvm-fast`) and a Garage node (150Gi, `lvm-bulk`) use different volume groups.
- **A node down**: Garage and Valkey keep their quorum. Both zot replicas serve every repository, but each volume is pinned to its node, so
  a replica on the lost node stays down until the node is back and the other one answers. The ARC runners pull through the
  `zot` ClusterIP Service (its endpoints drop the lost pod once it is NotReady) and fall back to the origin registry in between
  (`k8s/apps/arc-runner/configmap.yaml`).
- **More replicas**: raise `replicaCount`. Keep `topologySpreadConstraints` and the PodDisruptionBudget in mind.
- **Rendered manifests**: after editing `helm-release.yaml` run `make render-manifests RENDER_DIRS=./k8s/infra/registry-system/zot`.
