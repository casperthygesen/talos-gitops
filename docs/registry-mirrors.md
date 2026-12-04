# Registry mirrors (nodes and Flux charts)

Image pulls on a node go containerd, then Spegel, then zot, then the upstream registry:

```mermaid
flowchart TB
    subgraph node["Node (one of 4)"]
        kubelet["kubelet<br/>pulls an image"] --> containerd["containerd<br/>hosts.toml: Spegel, then zot"]
        spegel["Spegel<br/>node port 30020"]
    end
    containerd -->|"1 · asks Spegel first (20 ms)"| spegel
    spegel -->|"hit"| peers["Spegel on the other nodes"]
    containerd -->|"2 · miss: https, CA pinned"| zot["zot<br/>192.168.1.240:5000<br/>keeps a copy of every image"]
    zot -->|"3 · fetches on a miss,<br/>checks the tag each pull"| upstream["Upstream registries<br/>ghcr.io · quay.io · docker.io · …"]
    containerd -.->|"fallback: only if zot fails"| upstream
    trivy["Trivy scan jobs"] -->|"scans"| zot
```

After a Talos registry patch, and until the Spegel pods restart, containerd skips Spegel and goes to zot directly.

- containerd reads `/etc/cri/conf.d/hosts/<registry>/hosts.toml`. Talos writes these files from `patches/11-zot-mirrors.yaml`: seven registries, each pointing at its zot cache over https, with the root CA pinned. Spegel's init container (`k8s/infra/registry-system/spegel/`) saves them once to `_backup` and rewrites each file as Spegel first, then the saved hosts.
- Spegel answers from the other nodes. A miss goes to zot (`192.168.1.240:5000`), which fetches from upstream when it has to and keeps a copy. containerd goes to upstream by itself only when zot fails.
- Docker Hub images are written as `mirror.gcr.io/<path>`. The Polaris check `imageRegistry` fails CI for an image without a registry host or with `docker.io`.
- zot's certificate comes from `certificate-cluster-issuer` and lists `192.168.1.240`. The CA in the patch is the public part of `portableinfo-root-ca` (valid until 2036-11-07). If the CA is re-issued, update the patch.

## After changing a Talos registry patch

Talos rewrites the seven files on every change of its registry or CRI config (also at boot) and deletes everything else in that directory, including Spegel's `_backup`. Spegel is out of the chain until its init container runs again.

1. Apply the patch to the nodes.
2. Restart Spegel, one pod at a time: `kubectl -n registry-system rollout restart ds/spegel`. The PodSecurity warning is harmless (Spegel needs hostPath and root).
3. Check the init log of each new pod: `kubectl -n registry-system logs spegel-<id> -c configuration`. It should show `backing up containerd host configuration` and `prepending to existing containerd mirror configuration` for the seven registries.

## Checking that pulls take the whole path

- zot: `zot_repo_downloads_total` rises for a `ghcr-cache/...` repository that only kubelet pulls, for example `ghcr-cache/casperthygesen/talos-gitops/vex-cache`.
- Spegel: `spegel_mirror_requests_total` rises for the same registry. Without Spegel in the chain only the zot counter moves.
- A pull that skips zot still works (the image comes from upstream), so a broken chain is silent.
- Spegel's mirror is a NodePort, so a pull can be counted on any Spegel pod: compare the sum over the pods.

### Testing a miss on every node

Pull an image no node has, with a different tag per node (a node that already has a tag lets Spegel answer the others, which does not reach zot):

```sh
kubectl run pull-test  --restart=Never --image=mirror.gcr.io/library/busybox:1.36.1 --overrides='{"spec":{"nodeName":"talos-11a-esj"}}' -- true
kubectl run pull-test2 --restart=Never --image=mirror.gcr.io/library/busybox:1.36.0 --overrides='{"spec":{"nodeName":"talos-tba-msi"}}' -- true
kubectl run pull-test3 --restart=Never --image=mirror.gcr.io/library/busybox:1.35.0 --overrides='{"spec":{"nodeName":"talos-11a-esj"}}' -- true
```

Delete the pods afterwards. A working chain shows:

- a `Pulled` event within seconds, no `ErrImagePull`;
- in zot's log (`kubectl -n registry-system logs zot-0`): `Copy layer`, `pushing synced local image to local registry` and `successfully synced image` for `docker-hub-cache/library/busybox`;
- `spegel_mirror_requests_total{registry="mirror.gcr.io",cache="miss"}` goes up. Read its current value: the series only exists after its first request.

`zot_repo_downloads_total` does not move for these pulls. To see who reads a repository, count its requests in zot's log (`HTTP API` lines have `path` and `clientIP`) or use `zot_http_repo_latency_seconds_count{repo=...}`.

### Checking each node

Patch 11 is applied per node. The init log of a new Spegel pod shows what its node had when the pod started (`kubectl -n registry-system logs spegel-<id> -c configuration`).

- A node with the patch logs `backing up containerd host configuration` for the seven registries and for `192.168.1.240_5000_` (the TLS directory), then `prepending to existing containerd mirror configuration` seven times.
- A node without those lines had no Talos files when Spegel last started. Its pulls skip zot. Apply the patch and restart its Spegel pod.
- A pull test only proves the node that pulled. The scan pods run on one node, so they say nothing about the others.

## Alerts

The generic `ScrapeTargetDown` and workload alerts catch a zot or Spegel target that fails its scrape and a pod that is not ready. `k8s/infra/kube-prometheus-stack/prometheusrule-registry.yaml` adds:

- `ZotMetricsMissing` and `SpegelMetricsMissing`: a target no longer exists;
- `SpegelNotAdvertising`: a Spegel pod runs but `spegel_advertised_keys` is 0;
- `ZotServerErrors`: over 10% of zot's requests fail with 5xx.

A node whose `hosts.toml` lost Spegel or zot is not detected: use "Checking each node".

## Zot settings behind this path

`k8s/infra/registry-system/zot/zot.json`:

- One sync entry per registry, each `onDemand` with `tlsVerify`. Docker Hub, gcr, quay, k8s and google-ar use `maxRetries: 1` and `retryDelay: 5s`, so an unreachable upstream fails in seconds and zot serves its copy. The `ghcr.io` entries use `maxRetries: 5` and `disableHTTP2`.
- Repositories are the cache name plus the image path (`ghcr-cache/casperthygesen/talos-gitops/vex-cache`). `docker-hub-cache` serves both `docker.io` and `mirror.gcr.io`. `ghcr-cache` reaches private `casperthygesen` packages with `creds.json`.
- The only polled sync is for the Trivy databases (`trivy-db:2`, `trivy-java-db:1`, every hour). An on-demand `ghcr-private` entry for `casperthygesen/**` stays next to its retention policy; delete both when no such repository is left.
- Retention keeps the newest tag of every cache repository and, with `keepUntagged`, the newest and most recently pulled untagged manifest, so digest-pinned images stay available without internet. The caches and the catch-all policy also keep anything pulled or pushed within 168 hours; `pr/**` and `buildcache/**` keep 72.
- The images are in Garage (`k8s/infra/registry-system/zot/README.md`). The zot volume (20Gi, `lvm-fast`) only holds the root directory and the sync staging area. A PVC's storage class cannot change in place: recreate the StatefulSet and the PVC, and the cache refills on demand.

## Copies pushed by CI

`mirror-images.yaml` and `mirror-helmcharts.yaml` run on the `arc-mirror` runners. For every entry of `mirrored-images.yaml` and `mirrored-helmcharts.yaml` that zot does not hold, they scan the image with Trivy (a CRITICAL finding blocks the copy), copy it to zot with its upstream digest and sign it. They also run on pull requests, so a Renovate bump is in zot before it merges.

- The copy lands under the cache names above (`scripts/ci/mirror-dest.sh`).
- To copy one entry again: `gh workflow run mirror-images.yaml -f force=true -f entry=quay.io/jetstack/trust-manager:v0.26.0`. Charts work the same with `mirror-helmcharts.yaml`; `-f dry-run=true` only reads and scans.
- A tag in zot does not prove a copy: the pull-through cache creates it when anything pulls the image, including the Trivy scan of the workflow. If a scan or copy failed, copy that entry again by hand.
- `update-trivy-db-zot.yaml` keeps the Trivy databases in zot current.

## OCIRepositories (Flux charts)

source-controller has no containerd, so it cannot fall back to upstream like the nodes. Every OCIRepository reads its chart through zot's caches (`ghcr-cache`, `quay-cache`, `k8s-cache`, the names of `patches/11-zot-mirrors.yaml`):

```yaml
url: oci://${ZOT_MIRROR_GHCR:=ghcr.io}/traefik/helm/traefik   # ZOT_MIRROR_QUAY for quay.io, ZOT_MIRROR_K8S for registry.k8s.io
```

The variable defaults to the upstream registry, so CI, Renovate and `render-manifests.sh` read upstream; the cluster sets it, so Flux pulls through zot. The digest pin in `spec.ref` stays valid because zot keeps upstream manifests unchanged. The Polaris check `ociRepositoryViaZot` (`k8s/infra/policy-system/polaris/helm-release.yaml`) fails CI for an OCIRepository URL that does not use one of the variables (the dashboard also accepts the zot service host, because Flux has substituted the variables in live objects).

- **Variables:** `k8s/clusters/homelab/cluster-vars.env`, turned into the ConfigMap `cluster-vars`. One patch makes every Flux Kustomization substitute from it, so a new OCIRepository needs no wiring. A new upstream registry needs its own variable there and an alias in `renovate.json5`.
- **Without zot:** zot, Cilium and cert-manager come from OCIRepositories too, so a cluster rebuilt from empty cannot pull them from a zot that does not exist yet. Comment the variables out in `cluster-vars.env` for the first sync (also `TRUST_INJECT`, the Kyverno trust bundle switch), wait until `gitops-infra-registry-system` is Ready, then restore them. The same gets you past a zot that cannot start. The controllers' egress policy keeps ghcr.io and quay.io for this. On a running cluster a zot outage only holds back new chart versions, because source-controller keeps what it fetched.
- **Mirrored charts:** polaris, metrics-server, Redpanda `connect` and the JuiceFS CSI driver have no upstream OCI chart. `.github/workflows/helm-chart-sync.yaml` (configs in `scripts/ci/helm/`) copies them to `ghcr.io/casperthygesen/talos-gitops/charts`, and they are read from there through `ghcr-cache`. A new version appears in Git only after the sync pushed it.
- **TLS:** the FluxInstance patch in `k8s/clusters/homelab/flux-instance.yaml` mounts the trust-manager ConfigMap `portableinfo-ca-bundle` into source-controller (`SSL_CERT_DIR`) as an optional volume, so it starts before trust-manager exists. It is the one place that bypasses the Kyverno injection (`docs/security.md`, "Trust bundle injection").
- **Network policy:** `flux-system-egress-zot` (`k8s/infra/flux-system/`) and the `zot` policy in `k8s/infra/registry-system/networkpolicy.yaml`.
- **Renovate:** `registryAliases` maps each literal default (`${ZOT_MIRROR_GHCR:=ghcr.io}`) to its registry, so versions are looked up upstream.
- **Rendering:** `scripts/ci/render-manifests.sh` runs `flux envsubst` over `helm-repository.yaml`: upstream by default, through zot where `ZOT_MIRROR_*` is set. `make render-manifests-zot` renders through a local zot (`scripts/zot/compose.yaml`: same cache names, plain HTTP, no credentials or retention) and leaves it running; `make zot-down` stops it. `RENDER_DIRS="dir1 dir2"` limits the render.
- **e2e:** kind's CoreDNS gets a `hosts` entry for the zot service name, and `portableinfo-ca-bundle` comes from the runner's CA bundle (`scripts/ci/e2e/hooks.sh`, `scripts/ci/e2e/zot-mirror.sh`).

## Using Spegel alone

Set the Spegel values to `mirroredRegistries: []` and `prependExisting: false`, then restart the Spegel pods. Spegel then writes one `_default` mirror and zot serves Trivy only.
