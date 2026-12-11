# Storage (OpenEBS LVM and JuiceFS)

Two tiers: node-local volumes for almost everything (OpenEBS LVM, ReadWriteOnce), and one shared ReadWriteMany filesystem for the runner caches (JuiceFS, built on the first tier).

```mermaid
flowchart TB
    subgraph talos["Talos, per node (patches/homelab/nodes/*/lvm.yaml)"]
        fast["vg-fast<br/>free NVMe regions<br/>all 4 nodes"]
        bulk["vg-bulk<br/>SATA SSD or USB disk<br/>all 4 nodes"]
    end
    fast --> sf["StorageClass lvm-fast (default)<br/>xfs, RWO, node-local"]
    bulk --> sb["StorageClass lvm-bulk<br/>xfs, RWO, node-local"]
    sf --> apps["Databases, VictoriaMetrics, zot, runner scratch ..."]
    sb --> apps
    subgraph jfs["juicefs-system"]
        meta["juicefs-meta-db<br/>CNPG x3, 1 sync standby"]
        garage["Garage x3<br/>replication_factor 3"]
    end
    sf --> meta
    sb -->|"2 of 3 volumes"| garage
    sf -->|"1 of 3, temporary"| garage
    meta -->|"mTLS, no password"| fs["JuiceFS, RWX<br/>StorageClass juicefs<br/>mount pod per node, FUSE"]
    garage -->|"S3 key"| fs
    fs --> runners["Runner caches:<br/>dnf, cross-run"]
```

## OpenEBS LVM (`k8s/infra/openebs-system/`)

- The volume group is the tier: `vg-fast` is NVMe, `vg-bulk` slower disks. Talos builds them from free disk regions (`patches/homelab/nodes/<node>/lvm.yaml`).
- A volume lives on one node and has no redundancy and no thin provisioning. `WaitForFirstConsumer` lets the pod's node pick where it is created, and a pod cannot move to another node without its data. Check free space per group with `lvm_vg_free_size_bytes`; `openebs-system/prometheusrule.yaml` alerts below 20% (warning) and 10% (critical).
- Volumes expand (`allowVolumeExpansion`), never shrink.

## JuiceFS (`k8s/apps/juicefs-system/`)

- It gives the ARC runners caches that every runner shares, whichever node it lands on. Image storage stays on local volumes: overlay on FUSE is a bad idea.
- The ARC runners share two caches on it, `dnf-cache-jfs` and `cross-run-cache-jfs` (`k8s/apps/arc-runner/pvc.yaml`); a root init container owns the volume roots. Image storage (`/var/lib/containers`) is a per-runner volume on `lvm-fast`: two runners cannot share it, so no runner depends on one node and any of them can start anywhere, cold.
- Use it with `storageClassName: juicefs` and `ReadWriteMany`: each PVC is a subdirectory of one filesystem. The CSI driver runs in `juicefs-system` (privileged, with FUSE mount pods) and every image is pinned by digest, the mount image too (the driver's default is the moving `ce-nightly`).
- Metadata (files, directories) is in PostgreSQL, data blocks are in Garage. PostgreSQL takes a client certificate (mTLS), the role has no password. Garage cannot: S3 requests are signed with a key, generated in `secret-store-system`. Both run three copies on different nodes: one node lost keeps Garage's quorum (2 of 3) and CNPG promotes a replica; two lost stops Garage. No backups, the data is CI caches.
- Sizes: the shared runner caches peaked at 4.0 GiB in about 1.4k files over 3 days and the GitHub Actions cache at 5.7 GiB, so Garage holds 60 Gi of data and 1 Gi of metadata per node (usable: 60 Gi, every node has a full copy; the cache server is capped at 24 GiB on a 32 Gi volume), and each PostgreSQL instance 2 Gi.
- The GitHub Actions cache server (`k8s/apps/gha-cache/`) keeps its cache files on a JuiceFS volume and its metadata in a three-instance PostgreSQL (`gha-cache-db`, one node lost or rebooted keeps it running, client certificate, no password; SQLite on JuiceFS failed with `database is locked` and `disk I/O error` under parallel builds), so its pod can start on any node and the runners are not tied to one either (they spread over the nodes). Losing the volume or the database only costs a cold cache; cache files without a database row are deleted as orphans after 24 hours.
- Each node caches the blocks it reads in `/var/jfsCache`, capped at 5 Gi (the default is 100 GiB and 90% of the disk), so it shows up in the cockpit's `/var` row. The cache is safe to lose; the write cache stays off.
- The cockpit's Volumes panel links to the Volumes page (`k8s/apps/cockpit-system/volumes/`): every volume with usage and days until full, and a JuiceFS panel with the Garage and PostgreSQL health.
- A Garage page per cluster (`k8s/apps/cockpit-system/garage/`) shows its health and whether a volume replacement can move to the next node.
- Monitoring: the pods carry `prometheus-scrape: "true"`; `prometheusrule.yaml` alerts on a missing Garage node, lost quorum, a missing PostgreSQL instance and replication lag. `PersistentVolumeAlmostFull` and `PersistentVolumeCriticallyFull` skip the `juicefs` volumes (the kubelet reports the shared filesystem for them, not the PVC size); watch the quota with `juicefs quota get` and Garage in `data-garage-*`.

### Reclaiming space (`gc-cronjob.yaml`)

- Garage can hold blocks no file references (compaction, aborted uploads, deleted volumes). The CronJob `juicefs-gc` (Sundays 04:00) sets `trash-days` to 0 and runs `juicefs gc --delete`; its log shows the leaked count and size. Objects written in the last hour are skipped, so an in-flight upload survives. Run it now from the Run jobs page (`juicefs-system` has `claude-jobs/run`). It does not scale workloads: the quiet hour is the protection.
- The volume has `trash-days=0` (`format-options` in the `juicefs-volume` ExternalSecret, and the job's `juicefs config`), so deleted files stop counting toward the quota at once.
- Alerts: `JuiceFSGCFailed`, and `JuiceFSGCNotRunning` after 8 days without a success. Check the effect in `data-garage-*` usage and in `gha-cache-data-jfs` against its quota.

### Growing a JuiceFS volume

Everything is a change in Git, nothing is run by hand.

- **PostgreSQL:** raise `storage.size` in `postgres-cluster.yaml`. The operator resizes every PVC, online on OpenEBS LVM.
- **Garage:** raise the three `data-garage-<n>` sizes in `garage/pvc.yaml` and `clusterConfig.layout.capacity` in `garage/helm-release.yaml`, in one PR. Flux expands the PVCs online and the configure hook assigns the new capacity. Each node holds a full copy, so the usable space is that of the smallest one.
- Never change `persistence.*.size` in the HelmRelease. Garage is a StatefulSet and its `volumeClaimTemplates` are immutable (Kubernetes v1.37), which a Helm retry does not fix (`docs/helmrelease-conventions.md`). That is why the claims are in `pvc.yaml`: the StatefulSet creates a claim only if it is missing and never resizes it, so a claim from Git with the template's name is used as is.
- Do not run `garage layout apply` by hand at the same time: two applies of the same `--version` leave the cluster inconsistent.

## Runners

Sized from the peaks of the last 3 days; volumes are per runner and `lvm-fast` unless noted.

| Scale set | Runners (min to max) | Volumes per runner |
|---|---|---|
| `arc-homeserver-bootc-build` | 0 to 4 | `work` 16, `tmp` 16, `var-tmp` 24, rootful storage 32, rootless storage 28 Gi |
| `arc-talos-gitops-e2e` | 0 to 3 | `work` 2, `docker-lib` 12 Gi |
| `arc-talos-gitops-build` | 0 to 4 | `docker-lib` 20, `container-rootless-storage` 12, `work` 8, `var-tmp` 6, `tmp` 4 Gi |
| `arc-talos-gitops-light` | 0 to 8 | `work` 8, `tmp` 4 Gi |
| `arc-github-runner-bootc-iso` | 0 to 1 | `bootc-iso-cache-jfs` 20 Gi on `juicefs` (shared, ReadWriteMany) |
| `arc-github-runner-bootc-upload` | 0 to 1 | a 40 Gi emptyDir |
| Renovate (`RenovateJob`) | 3 in parallel for 9 repositories | scratch 2 Gi, containerbase 3 Gi |

The rootful storage stays at 32 Gi: the `homeserver-gui` build fails unless 20 GB are free at its start.

The `homeserver-gui` build keeps a layer cache in zot (`buildcache/homeserver-gui`, `homeserver-bootc`'s build workflow): every self-hosted runner reads it, `main` writes it, and a weekly `CACHE_BUST` build argument expires the package layers so updates are never frozen. A pull request reads main's cache and writes the one repository `buildcache/pr/homeserver-gui` that all pull requests share, so there is no copy of the layers per pull request. zot keeps a main cache tag for 72 hours after its last push or pull and a pull request cache tag for 24 hours (`buildcache/**` retention in `zot.json`); the `buildcache/<image>:pr-<number>` tags of the `build-release-image` workflow follow the 24 hours too. That cache, not a runner's local volume, is what makes a new runner start warm.

## Which to use

Default to `lvm-fast`; `lvm-bulk` for large, cold data. Use JuiceFS only where several pods on different nodes must write the same files, and not for databases or container image storage.

## Garage for apps (`k8s/apps/garage-system/`)

- A shared S3 for app caches: three Garage nodes, `replication_factor` 3, `lvm-fast` for both metadata (1Gi) and data (20Gi per node, sizes in `garage/pvc.yaml`). One bucket and one key per app (`renovate`, `urlshare`, `fileserver`); an app copies its key Secret to its own namespace with an ExternalSecret reading the same store entry (`<app>-s3-key`).
- It is separate from the Garage in `juicefs-system` on purpose: the RWX layer must not share an outage or an upgrade with the apps. Unlike a volume, a bucket is not tied to a node, so an app using it can run anywhere.
- S3 (3900) is allowed only from the pods that own a bucket (`garage` policy in `ciliumnetworkpolicy.yaml`): add an ingress rule when an app joins.
