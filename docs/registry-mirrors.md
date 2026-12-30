# Registry mirrors (nodes and Flux charts)

Image pulls on a node go containerd, then Spegel, then zot. zot has no connection to the internet: the mirror workflows fill it, and nodes never pull from upstream (`skipFallback` in `patches/shared/zot-mirrors.yaml`): an image that zot lacks fails to pull. Talos verifies the cosign signature of every pulled image (`patches/shared/image-verification.yaml`). Both patches apply to the nodes of `homelab` and to the single-node `homelab-runners` cluster.

```mermaid
flowchart TB
    subgraph node["Node (one of 4)"]
        kubelet["kubelet<br/>pulls an image"] --> containerd["containerd<br/>hosts.toml: Spegel, then zot"]
        spegel["Spegel<br/>node port 30020"]
    end
    containerd -->|"1 · asks Spegel first (20 ms)"| spegel
    spegel -->|"hit"| peers["Spegel on the other nodes"]
    containerd -->|"2 · miss: https, CA pinned"| zot["zot<br/>192.168.1.240:5000<br/>keeps a copy of every image"]
    upstream["Upstream registries<br/>ghcr.io · quay.io · docker.io · …"] -->|"source"| mirror["Mirror workflows<br/>scan, copy, sign"]
    mirror -->|"copy"| zot
    trivy["Trivy scan jobs"] -->|"scans"| zot
```

After a Talos registry patch, and until the Spegel pods restart, containerd skips Spegel and goes to zot directly.

- containerd reads `/etc/cri/conf.d/hosts/<registry>/hosts.toml`. Talos writes these files from `patches/shared/zot-mirrors.yaml`: seven registries, each pointing at its zot cache over https, with the root CA pinned. Spegel's init container (`k8s/infra/registry-system/spegel/`) saves them once to `_backup` and rewrites each file as Spegel first, then the saved hosts.
- Spegel answers from the other nodes. A miss goes to zot (`192.168.1.240:5000`), which serves what the mirror workflows copied into it and answers 404 for anything else. There is no fallback to upstream, so the pull fails.
- Docker Hub images are written as `mirror.gcr.io/<path>`. The Polaris check `imageRegistry` fails CI for an image without a registry host or with `docker.io`.
- zot's certificate comes from `certificate-cluster-issuer` and lists `192.168.1.240`. The CA in the patch is the public part of `portableinfo-root-ca` (valid until 2036-11-07). If the CA is re-issued, update the patch.

## After changing a Talos registry patch

Talos rewrites the seven files on every change of its registry or CRI config (also at boot) and deletes everything else in that directory, including Spegel's `_backup`. Spegel is out of the chain until its init container runs again.

1. Apply the patch to the nodes.
2. Restart the Spegel DaemonSet, one pod at a time (the PodSecurity warning is harmless: Spegel needs hostPath and root).
3. The init log of each new pod should say `backing up containerd host configuration` and `prepending to existing containerd mirror configuration` for the seven registries.

## Checking that pulls take the whole path

- zot: `zot_repo_downloads_total` rises for a `ghcr.io/...` repository that only kubelet pulls, for example `ghcr.io/casperthygesen/talos-gitops/vex-cache`.
- Spegel: `spegel_mirror_requests_total` rises for the same registry. Without Spegel in the chain only the zot counter moves.
- A pull of an image that is missing in zot fails (`ErrImagePull`); nothing is fetched from upstream.
- Spegel's mirror is a NodePort, so a pull can be counted on any Spegel pod: compare the sum over the pods.

### Testing a miss on every node

A pull test needs an image that is in zot and that no node has, with a different tag per node (a node that already has a tag lets Spegel answer the others, which does not reach zot). A working chain shows:

- a `Pulled` event within seconds, no `ErrImagePull`;
- in zot's log: `HTTP API` lines for the repository with the node's address and status 200;
- `spegel_mirror_requests_total{cache="miss"}` goes up for the registry. Read its current value: the series only exists after its first request.

`zot_repo_downloads_total` does not move for these pulls. To see who reads a repository, count its requests in zot's log (`HTTP API` lines have `path` and `clientIP`) or use `zot_http_repo_latency_seconds_count{repo=...}`.

### Checking each node

Patch 11 is applied per node. The init log of a new Spegel pod (container `configuration`) shows what its node had when the pod started.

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

- No `sync` extension and no credentials: zot only holds what the mirror workflows and `helm-chart-sync.yaml` pushed, and nothing reaches it from upstream. The `zot` network policy has no egress to the internet. Repositories are the registry host plus the image path (`ghcr.io/casperthygesen/talos-gitops/vex-cache`); `docker.io` and `mirror.gcr.io` are separate.
- Retention keeps the 5 most recently pushed image tags of every repository of the mirrored registries (`docker.io`, `mirror.gcr.io`, `ghcr.io`, `gcr.io`, `quay.io`, `registry.k8s.io`, `us-docker.pkg.dev`), and nothing is pulled back from upstream, so this is the whole history that a rollback can use. The cosign tags of a version (`sha256-<digest>.sig`, `.att`, `.sbom`) are kept by a rule of their own, so they do not use up the 5 (an expression for "does not start with `sha256-`" selects the image tags; zot's patterns are regular expressions without negation). The cosign tags of a deleted version stay, a few KB each; the lists name at most 3 tags of a repository. The platform images of a kept manifest list stay; the untagged manifests of deleted tags go after the 24 hour delay. `trivy-db`, `trivy-java-db` and `vex-cache` keep every tag but only the newest and the most recently pulled untagged manifest, so the replaced databases do not pile up. `pr/**` and `buildcache/**` keep 72 hours, every other repository only what was pulled or pushed within 168 hours, so a registry that is not in the list above loses its tags a week after the last use: add a new mirrored registry to the policy in `zot.json`.
- The images are in Garage (`k8s/infra/registry-system/zot/README.md`). The zot volume (20Gi, `lvm-fast`) only holds the root directory. A PVC's storage class cannot change in place: recreate the StatefulSet and the PVC; the images in Garage stay.

## Copies pushed by CI

`mirror-images.yaml` and `mirror-helmcharts.yaml` run on the `arc-mirror` runners. For every entry of `.github/mirror/mirrored-images.yaml` and `.github/mirror/mirrored-helmcharts.yaml` that zot does not hold, they scan the image with Trivy (a CRITICAL finding blocks the copy), copy it to zot with its upstream digest and sign it. They also run on pull requests, so a Renovate bump is in zot before it merges. An entry by digest is stored under the tag `pin-<first 16 hex of the digest>`: the name derives from the content, so it is written once, and the retention rule for the 5 most recent tags keeps the copy (an untagged manifest would go after a week without a pull). The scan comment of a bump compares the new tag with the one it replaces (the tag the pull request removed from the list; with several or no removed tags there is no comparison).

The lists of `.github/mirror/`, the public keys of `mirror-verify-keys/` and the code of the signer are ConfigMaps (`mirror-lists`, `mirror-signer-code` in `mirror-signer-system`) that `publish-manifests.yaml` generates into the artifact (`scripts/ci/gen-mirror-signer-configmap.py`). `mirror-lists` has its own Flux Kustomization, `gitops-infra-mirror-lists`, with no `dependsOn`, so a bump of an image in a layer that `gitops-infra-registry-system` waits for (bootstrap, controllers) still reaches the signer; nothing generated is in the repository, and the `kustomize` job of `validate.yaml` builds the result. A list bump that reaches `main` publishes a new artifact.

The `mirror-signer` CronJob in `mirror-signer-system` (zone `egress`) signs and attests every copy with the images key; how it works, what needs the internet and the online zone design are in `k8s/infra/mirror-signer-system/mirror-signer/README.md`. The mirror workflows scan, verify and copy; they hold no signing key. The copies carry no `vuln` attestation: the scan result stays in the workflow run and its pull request comment.

- The `# renovate:` depName of a list entry is the name the manifest writes (`mirror.gcr.io/...` for Docker Hub images), so Renovate changes the manifest and the entry in one pull request. The checks "Images are in the mirror lists" and "Charts are in the mirror list" (the `list-gate` jobs of the two workflows) are required by the `main-protection` ruleset, so a bump that leaves one of them behind cannot merge.
- Our own images (`ghcr.io/casperthygesen/**`) and the charts of `helm-chart-sync.yaml` are in the same lists. Renovate bumps their manifests and list entries in one pull request, so the copy exists before the merge.
- The mirror-signer CronJob and the `arc-mirror` scale set run on mirror copies that only they can get signed, so each has its own list entry and moves in a Renovate pull request of its own, after the bump of the same image elsewhere. `mirror-image-signed.yaml` fails that pull request until the new digest is signed in zot; re-run it then, and do not merge while it is red.
- **What a copy's signature means.** The run resolves the upstream digest once and works on that digest: the checks and the copy (by digest, not by tag; skopeo fails if the registry serves another one). The mirror-signer resolves the digest again, requires zot to hold the same one, and signs it.
  - The manifests pin every image as tag@digest and nodes pull the pin, so an image that a manifest pins is listed by that digest (`- "sha256:<hex>" # <tag>`), and `scripts/ci/check-mirror-lists.py` requires the entry for every pinned digest. The copy is by digest: a tag that upstream moves later changes nothing, where a tag entry would keep the first copy of the tag (the `mirror` user may only create tags) and leave nodes with a pin that zot does not hold. The images of Talos, which it pulls by tag, are tag entries.
  - `.github/mirror/mirror-verify.yaml` and `scripts/ci/upstream_verify.py`: every mirrored repository needs a rule there, and the entry is verified against it before the copy. Rules match repositories by glob and name the signing workflow (`github`, `workflow`) or a key; `unsigned: true` records, with a comment, that a project publishes no signature. A rule can also require a signed SLSA provenance attestation whose predicate names the source repository (`provenance`). A failed check fails the entry unless the rule has `enforce: false`, which a new rule starts with. An image that no rule matches fails the entry (`upstream_verify.py` exits with status `none`), the mirror-signer refuses it, and `scripts/ci/check-mirror-lists.py` fails a pull request that adds a list entry without a rule. The runner checks every copy; the mirror-signer runs the same script before it signs, with the same egress (registries and Sigstore).
  - Renovate does not bump a digest alone (`.github/renovate.json5`): the pin of an image moves with a tag bump, and the digest entry of the list (digest and `# <tag>` comment) moves with it in the same pull request. A patch bump of an image automerges only if it is one of ours (`ghcr.io/casperthygesen/**`) or has a signature-checking rule in `mirror-verify.yaml` (a rule without `unsigned: true`); every other image's patch bump is reviewed. Renovate cannot read `mirror-verify.yaml`, so the two `packageRules` that say this repeat its repositories, and `scripts/ci/check_renovate_verified_images.py` (the lint job of `validate.yaml`) fails when they differ: add a verifying rule and its entry in the same pull request. A release also waits 3 days (`minimumReleaseAge`) before Renovate opens a pull request; our own images, pins and the KubeVirt, CDI, Cilium and Trivy groups are exempt, and registries that publish no release time (`ghcr.io`, `quay.io`, `mirror.gcr.io`, `registry.k8s.io`) cannot be aged.
  - Our own images (`ghcr.io/casperthygesen/**`) are signed keyless on `main` by the workflow that builds them (`build-release-image.yaml`, `build-patched-images.yaml`, `scan-and-vex-cache.yaml`), by digest, with the GitHub OIDC identity of that workflow on `refs/heads/main`; the job verifies the signature right after signing. The build runners reach Fulcio, Rekor and the TUF CDN for it (`k8s/apps/arc-runner/networkpolicy.yaml`). Tags built before the signing step carry no signature.
  - The signature of the copy carries the annotations `source`, `source-digest` and `upstream-verified` (`verified:<identity>`, `unsigned`, or `failed` for a rule with `enforce: false` whose check failed; a copy that fails an enforced check, or has no rule, is not signed). Read them with `cosign verify --key cosign/images.pub --insecure-ignore-tlog <zot>/<reference> | jq '.[].optional'`.
  - The provenance attestation (SLSA v1) names the source image as a resolved dependency and carries the hash of the lists the signer ran with, the commit, repository and ref of the publish run (`source.json` in the ConfigMap `mirror-source`, which the generator writes from the environment of that run) and its URL as `invocationId`. `source.json` also holds the hash of the lists published with it: the signer works on one copy of the lists taken at start and refuses to sign if its hash differs or `source.json` is missing, so a commit is never paired with other lists. Reloader ignores `mirror-source` so that each commit does not start a Job.
- The copy lands at `<zot>/<source reference>`, for example `192.168.1.240:5000/quay.io/jetstack/trust-manager:v0.26.0`.
- To copy one entry again, run the workflow from the Actions tab with `force` on and `entry` set (for example `quay.io/jetstack/trust-manager:v0.26.0`). `dry-run` only reads and scans.
- Only the workflows write to zot, so a tag in zot is a copy. If a scan or copy failed, run the workflow again with `force` and `entry`.
- If zot's data is lost, nothing else holds a copy: run `mirror-images.yaml` and `mirror-helmcharts.yaml` with `force` on (the lists are complete, `Images are in the mirror lists` and `Charts are in the mirror list` fail a pull request that uses anything that is not in them), then `update-trivy-db-zot.yaml` (the databases). The copies are scanned again, so a CRITICAL finding that appeared since blocks that entry.
- `update-trivy-db-zot.yaml` keeps the Trivy databases in zot current.

## OCIRepositories (Flux charts)

source-controller has no containerd, so it cannot fall back to upstream like the nodes. Every OCIRepository reads its chart through zot, under the registry host names of `patches/shared/zot-mirrors.yaml`:

```yaml
url: oci://${ZOT_MIRROR_GHCR:=ghcr.io}/traefik/helm/traefik   # ZOT_MIRROR_QUAY for quay.io, ZOT_MIRROR_K8S for registry.k8s.io
```

The variable defaults to the upstream registry, so CI, Renovate and `render-manifests.sh` read upstream; the cluster sets it, so Flux pulls through zot. The digest pin in `spec.ref` stays valid because zot keeps upstream manifests unchanged. The Polaris check `ociRepositoryViaZot` (`k8s/infra/policy-system/polaris/helm-release.yaml`) fails CI for an OCIRepository URL that does not use one of the variables (the dashboard also accepts the zot service host, because Flux has substituted the variables in live objects).

- **Variables:** `k8s/clusters/homelab/cluster-vars.env`, turned into the ConfigMap `cluster-vars`. One patch makes every Flux Kustomization substitute from it, so a new OCIRepository needs no wiring. A new upstream registry needs its own variable there and an alias in `.github/renovate.json5`.
- **Without zot:** zot, Cilium and cert-manager come from OCIRepositories too, so a cluster rebuilt from empty cannot pull them from a zot that does not exist yet. Comment the variables out in `cluster-vars.env` for the first sync (also `TRUST_INJECT`, the Kyverno trust bundle switch), wait until `gitops-infra-registry-system` is Ready, then restore them. The same gets you past a zot that cannot start. The Flux pods have no internet egress: the temporary policy and the order of steps are in `docs/runbooks/flux-without-zot.md`. On a running cluster a zot outage only holds back new chart versions, because source-controller keeps what it fetched.
- **Mirrored charts:** polaris, metrics-server, Redpanda `connect` and the JuiceFS CSI driver have no upstream OCI chart. `.github/workflows/helm-chart-sync.yaml` (configs in `scripts/ci/helm/`) copies them to `ghcr.io/casperthygesen/talos-gitops/charts`, and they are read from there through zot's `ghcr.io`. A new version appears in Git only after the sync pushed it.
- **TLS:** the FluxInstance patch in `k8s/clusters/homelab/flux-instance.yaml` mounts the trust-manager ConfigMap `portableinfo-ca-bundle` into source-controller (`SSL_CERT_DIR`) as an optional volume, so it starts before trust-manager exists. It is the one place that bypasses the Kyverno injection (`docs/security.md`, "Trust bundle injection").
- **Network policy:** `flux-system-egress-zot` (`k8s/infra/flux-system/`) and the `zot` policy in `k8s/infra/registry-system/networkpolicy.yaml`.
- **Renovate:** `registryAliases` maps each literal default (`${ZOT_MIRROR_GHCR:=ghcr.io}`) to its registry, so versions are looked up upstream.
- **Rendering:** `scripts/ci/render-manifests.sh` runs `flux envsubst` over `helm-repository.yaml`: upstream by default, through zot where `ZOT_MIRROR_*` is set. `make render-manifests-zot` renders through a local zot (`scripts/zot/compose.yaml`: same cache names, plain HTTP, no credentials or retention).
- **e2e:** kind's CoreDNS gets a `hosts` entry for the zot service name, and `portableinfo-ca-bundle` comes from the runner's CA bundle (`scripts/ci/e2e/hooks.sh`, `scripts/ci/e2e/zot-mirror.sh`).

## The manifests artifact

`publish-manifests.yaml` pushes and signs the manifests artifact (`ghcr.io/casperthygesen/manifests/talos-gitops`, Flux key) in ghcr.io (job `publish`). The job `zot` on the mirror runner then
copies that digest to `<zot>/ghcr.io/casperthygesen/manifests/talos-gitops:<short sha>`, signs the digest in zot with the Flux key, checks it with `cosign verify --key cosign/flux.pub` and moves `latest` last.
The artifact is under the `ghcr.io/**` retention rule (the 5 newest tags and their signatures), which is also the rollback depth.

The FluxInstance syncs the copy in zot, so a restarted source-controller, which keeps its artifacts in an `emptyDir`, does not need GitHub.

- **Url:** `k8s/clusters/homelab/kustomization.yaml` replaces the registry host of `spec.sync.url` (and of `spec.distribution.artifact`, below) with `ZOT_MIRROR_GHCR` of `cluster-vars.env`.
- **Poll:** the webhook receiver fires when ghcr.io has the package, before the copy in zot is done, so the 1 minute `sync.interval` is what brings a new revision in.
- **Failure:** if the job `zot` fails, the sync stays on the previous revision and running workloads are unaffected; run `publish-manifests.yaml` again from the Actions tab. If zot loses its data,
  refill it with the mirror workflows and run the same workflow. A cluster rebuilt from nothing sets the `ZOT_MIRROR_*` variables to their upstream registries for the first sync (`cluster-vars.env`).

## The Flux distribution

The operator builds Flux from `spec.distribution.artifact` (`ghcr.io/controlplaneio-fluxcd/flux-operator-manifests`, pinned by tag and digest in `k8s/clusters/homelab/flux-instance.yaml`).
It pulls the artifact itself, not containerd, so the registry host is replaced by `ZOT_MIRROR_GHCR` of `cluster-vars.env` when `k8s/clusters/homelab/kustomization.yaml` is built (a `${ZOT_MIRROR_GHCR:=ghcr.io}`
variable would not work: the flux-system Kustomization that applies the FluxInstance has no `postBuild`). The kind overlays (also kind-ci, which has a zot) remove the field: `scripts/kind/up.sh` installs the operator without the CA mount, so it builds Flux from the manifests embedded in its image.

- **Mirror:** the artifact is an entry of `.github/mirror/mirrored-helmcharts.yaml`, and `check-mirror-lists.py charts` requires it. The entry is the digest of the artifact pin, with the tag as its comment. Renovate bumps the FluxInstance and the entry in one pull request; keep the tag equal to the operator version.
- **Controller images:** the operator works out the controllers from `distribution.version` and the artifact, so no manifest names them. `.github/mirror/mirrored-images.yaml` lists the four `ghcr.io/fluxcd/*-controller` images;
  `update-mirror-lists.yaml` commits their digest entries to a Renovate pull request (`scripts/ci/update-mirror-flux.py`: `flux-operator build instance` names the controllers, the distribution artifact their digests), and
  `check-mirror-lists.py images` fails a pull request whose Flux version needs an image that is not listed. The nodes pull them as `ghcr.io/fluxcd/...` through containerd and Spegel to zot,
  so `distribution.registry` stays on ghcr.io. The Flux of the isolated cluster is rendered with the same digests (`scripts/ci/update-isolated-flux.sh`).
- **TLS and network:** the operator mounts `portableinfo-ca-bundle` (`SSL_CERT_DIR`, optional volume) like source-controller; `flux-system-egress-world-operator` and the `zot` policy allow the connection.
- **Without zot:** the operator keeps running Flux without the artifact it already built; a new cluster sets the `ZOT_MIRROR_*` variables to their upstream registries for the first sync (`docs/runbooks/flux-without-zot.md`).

## Using Spegel alone

Set the Spegel values to `mirroredRegistries: []` and `prependExisting: false`, then restart the Spegel pods. Spegel then writes one `_default` mirror and zot serves Trivy only.
