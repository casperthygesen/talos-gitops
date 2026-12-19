# zot registry

zot is the image and chart mirror and the CI registry of the cluster (`docs/registry-mirrors.md`). It runs as 2 replicas on different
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
| Secrets `garage-secrets`, `garage-s3-key` | External Secrets from `secret-store-system` (`zot-garage-*`) |
| Network policies | `../networkpolicy.yaml` |

## Things to know

- **Not zot's scale-out `cluster` mode, on purpose.** Both replicas serve every repository, so a node can be in maintenance
  without any repository becoming unavailable (cluster mode makes a down replica's repositories unavailable). A single replica
  would not survive a drain either, because its `lvm-fast` volume is pinned to a node.
- **Known race.** zot's store lock is per process, so two replicas updating the same repository at the same time can overwrite
  each other's `index.json` and lose a tag. In the cache repositories that is a later cache miss. A direct push to `pr/**` or
  `buildcache/**` has to be rerun. The ARC runners fall back to the origin registry if zot is unavailable.
- **GC once a day.** zot's store has one write lock for every repository, and garbage collection takes it for each repository in
  turn (seconds each on Garage), stalling every push and the pulls queued behind it on that replica. Retention windows are 72h or
  longer, so `gcInterval` is `24h`.
- **zot does not sync from the internet.** It has no `sync` extension and no egress to the registries. Everything in it was copied there
  by the mirror workflows (`mirror-images.yaml`, `mirror-helmcharts.yaml`, `helm-chart-sync.yaml`), and the Trivy databases by
  `update-trivy-db-zot.yaml`. A pull of something that is not there fails, which is
  what the lists and their check are for (`docs/registry-mirrors.md`).
- **`http.writeTimeout` is `15m`, not zot's default `60s`.** It is an absolute deadline for writing a whole response, and Go's HTTP/2
  server answers it by resetting the stream, which a client sees as `stream error: stream ID n; INTERNAL_ERROR; received from peer`
  (zot logs `failed to copy data into http response: i/o timeout`). A large layer (the runner image has layers of 300-470 MB) easily
  outlasts 60s for a client that reads slowly or pulls many layers at once, as Trivy does on the ARC runners, even when the blob is
  already in Garage. The slowest layer streams seen ran at about
  5 MB/s (2026-11-30), so 15m covers a layer of about 4.5 GB at that rate, roughly 9 times the largest layer seen (470 MB); raise it if
  a larger layer is cached. The cost is that a stalled client can hold its connection that long, and a hung Garage node keeps
  streams open that long (`idleTimeout` is fixed at 120s and only covers idle connections). `readTimeout` (also `60s`, the whole
  request including an upload body) is left alone: no failed push was seen.
- **The zot volume** is `20Gi` and only holds the root directory. `volumeClaimTemplates` are immutable, so
  changing `pvc.storage` fails the Helm upgrade (`docs/helmrelease-conventions.md`): delete the StatefulSet's claims and recreate the release.
- **Valkey keys** start with the hash tag `{zot}` (`keyprefix` in `zot.json`). Do not remove the braces (see `valkeycluster.yaml`).
- **The `garage-layout` Job** assigns the nodes and creates the bucket and key. Delete it to run it again.

## Identities

zot authenticates by client certificate only; the common name is the identity (`zot.json`, `accessControl`). `mirror` (the mirror runners) may read and create, `signer` also update, `build` read, and `registry-admin` read and delete: its certificate is held by the Registry delete page only (`k8s/apps/registry-admin-system/README.md`). Nothing else can delete a tag; retention and garbage collection remove what the policies in `zot.json` select.

## Signatures

The mirror-signer signs every copy with the key in `cosign/images.pub`. zot's `trust` extension verifies those signatures against the key in
`zot-cosign-key` (`configmap.yaml`, mounted as `<rootDirectory>/_cosign/cosign.pub`) when an image is pushed and every 2 hours, and the
search API reports the result per image. It reports only: zot rejects no push or pull for a missing or bad signature. The alerts are
`ZotUntrustedImages` and `ZotSignatureCheckStale` (`k8s/apps/cockpit-pages-system/registry/prometheusrule.yaml`), fed by the signature check in
the registry pod, which sets `zot_image_untrusted{image="<repo>:<tag>"}` to 1 for every mirrored image with no signature that verifies. The alert fires only for images a pod uses (`kube_pod_container_info`): copies for open pull requests are signed after the merge.

The images that are not trusted, from a pod in the cluster:

```
curl -sk https://zot.registry-system.svc:5000/v2/_zot/ext/search -H 'Content-Type: application/json' \
  -d '{"query":"{ ImageList(repo: \"\", requestedPage: {limit: 0, offset: 0}) { Results { RepoName Tag IsSigned SignatureInfo { Tool IsTrusted } } } }"}' \
  | jq -r '.data.ImageList.Results[] | select((.Tag | test("^sha256-[0-9a-f]{64}\\.[a-z0-9]+$") | not) and ((.SignatureInfo // []) | any(.IsTrusted) | not)) | .RepoName + ":" + .Tag'
```

The cache repositories (`buildcache/**`, `pr/**`) and the Trivy and VEX databases are copied without a signature and are not counted.

## Draining a node

`lvm-fast` volumes are pinned to their node, so a zot, Garage or Valkey pod evicted from a cordoned node stays `Pending` until the
node is back. A node can hold several Valkey pods (replicas of different shards). The Valkey budgets are per shard (`valkey/pdb.yaml`), so a drain,
such as an Omni upgrade, evicts them all. They do not keep a second node from draining at the same time, so drain one node at a time and wait for
the `ValkeyCluster` to be `Ready` before the next.

Roles change after a failover, so a node can end up holding two or three primaries, and losing it then takes the majority of primaries with it.
Before draining a node, put `kubectl -n registry-system get valkeynodes` (role and pod) next to `kubectl -n registry-system get pods -o wide`
(node). If the node holds more than one primary, fail them over first (`valkey-cli cluster failover` on the replica of each, one at a time) (#2626).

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
