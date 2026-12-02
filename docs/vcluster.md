# Virtual clusters

A design for running the workloads that talk to the internet — the ARC runners and Renovate — in a vCluster instead of
next to everything else in the host cluster. It starts with one virtual cluster that holds an echo pod and nothing
else, and grows into it.

## What a virtual cluster is and is not here

vCluster runs a control plane (API server, controller manager, CoreDNS, a backing store) as an ordinary pod in a host
namespace. A pod created against that API server is **rewritten and created as a real pod in the host namespace**, on
the same Talos nodes, by the syncer. It is not a node, not a VM and not a sandbox.

| Still applies to a synced pod | Consequence |
|---|---|
| The host namespace's Pod Security Admission level | A dind runner still needs a `privileged` host namespace |
| The host namespace's CiliumNetworkPolicies | The ~80-host egress allowlist of `docs/runners.md` keeps working, unchanged in kind |
| `require-image-digest` (VAP) and `casperthygesen-images` (Kyverno) | A workload inside the virtual cluster that uses a floating tag is rejected *by the host*, with an error that surfaces in the virtual cluster as a failed pod sync |
| `inject-trust-bundle` (Kyverno mutating) | The CA bundle is injected into the host pod at creation; the virtual pod spec does not show it |
| The node kernel, the containerd socket a privileged pod can reach | Unchanged. Shared nodes are not a boundary against a workload that is already privileged |

What is actually gained, strongest first:

- **Two cluster-scoped RBAC grants leave the host cluster.** `renovate-operator`'s ClusterRole
  (`k8s/apps/controllers/renovate-operator/rendered/clusterrole/`) carries `secrets: [get, create, update, delete]`
  with no `resourceNames`, bound by a ClusterRoleBinding: that ServiceAccount can `get` any Secret in any namespace
  today, `flux-system/sops-age` included. It has no `list`/`watch`, so it must know the name — which is in Git. The
  ARC controller's ClusterRole
  (`k8s/apps/controllers/actions-runner-controller/rendered/manager_cluster_role.yaml`) carries cluster-wide
  `roles: patch` and `list`/`watch` on `roles`, `rolebindings`, `serviceaccounts` and `pods`. Inside a virtual
  cluster both grants still exist, over a cluster that contains only the edge tier.
  Neither grant *needs* a virtual cluster to be narrowed: the Renovate operator chart has
  `rbac.ownNamespaceOnly: true`, which drops the ClusterRole and ClusterRoleBinding and leaves a Role in
  `renovate-system` (the cost is `ClusterRenovateJobTemplate` support and watching only its own namespace, and
  there is one `RenovateJob`, in that namespace). That is worth doing on its own, before and regardless of any of
  this.
- **The GitOps path narrows.** Flux reconciles everything with host cluster-admin today. The contents of
  `k8s/vclusters/edge/` would be applied with a kubeconfig that is admin of the *virtual* cluster only, so a manifest
  merged there cannot create a host ClusterRoleBinding or read a host Secret. That is a second line behind branch
  protection and code-owner review.
- **A different trust root for tokens, not just narrower RBAC.** A workload's ServiceAccount token is signed by the
  virtual cluster's CA and is not a credential against the host API server at all.
- **Separate CRDs and controllers.** ARC, the Renovate operator and their webhooks stop being objects in the host
  API server.
- **A place to put a second Flux tree** without giving it the host's cluster-admin.

The API boundary is worth less for the runner *pods* than it looks: `k8s/apps/arc-runner/networkpolicy.yaml` has no
`kube-apiserver` egress entity, so a runner pod's token is already unusable against the host API. The gain there is
defence in depth behind a control that already exists. The controller grants above are where the change is real.

Two things get worse:

- **Host admission loses sight of non-pod objects.** Deployments, StatefulSets and Namespaces created inside the
  virtual cluster never reach the host API server, so `require-trust-bundle-reload` and
  `require-namespace-psa-enforce` no longer evaluate that tier. Pods still hit `require-image-digest` and
  `casperthygesen-images`, so pod-level policy is kept and workload-level policy is lost unless it is re-created
  inside.
- **The syncer is a new privileged component.** Its ServiceAccount holds full write in its host namespace —
  `secrets`, `configmaps`, `pods`, `pods/exec` — plus cluster-scoped *read* on `storageclasses`, `csinodes`,
  `csidrivers` and `csistoragecapacities`. That is narrower than the two grants it replaces, but it is new, and it
  holds the virtual cluster's certificate authority.

And what does not change at all: **node escape**. A privileged dind container is privileged on the same Talos node;
an escape reaches the kubelet credentials and the Secrets of every pod on that node. That is the dominant risk for
the runners and a virtual cluster does nothing about it.

vCluster's own documentation is explicit that shared host nodes are a model for *trusted* tenants, not a security
boundary against untrusted ones. If a real boundary is wanted later, the escalation is private nodes (dedicated
worker nodes joined to the virtual cluster) — and KubeVirt is already installed, so those nodes could be VMs on the
same hardware. That is out of scope below but is the reason the layout keeps the virtual cluster's contents in their
own directory.

## Shape

One virtual cluster, `edge`, in the host namespace `vcluster-edge`.

```mermaid
flowchart TB
  subgraph host["host cluster (Talos)"]
    flux["flux-system<br/>kustomize-controller"]
    subgraph ns["namespace vcluster-edge"]
      cp["StatefulSet edge<br/>apiserver + controller-manager + syncer<br/>sqlite on lvm-fast PVC"]
      dns["CoreDNS (of the virtual cluster)"]
      pods["synced pods:<br/>echo → later runners, renovate"]
    end
    api["host kube-apiserver"]
  end
  flux -->|"Kustomization app-vcluster-edge<br/>(host objects)"| ns
  flux -->|"Kustomization vcluster-edge<br/>kubeConfig.secretRef"| cp
  cp -->|"creates/updates"| pods
  cp --> api
  pods --> dns
```

### Chart and images

The vCluster chart is published only to the HTTP Helm repository `https://charts.loft.sh`; there is no public OCI
chart on ghcr.io (`ghcr.io/loft-sh/charts/vcluster` does not resolve). That is the case `scripts/ci/helm/` already
handles for Polaris and the JuiceFS CSI driver: add `scripts/ci/helm/load-loft-charts.yaml`, let
`.github/workflows/helm-chart-sync.yaml` mirror it to `ghcr.io/casperthygesen/talos-gitops/charts`, and point an
OCIRepository at `oci://${ZOT_MIRROR_GHCR:=ghcr.io}/casperthygesen/talos-gitops/charts/vcluster`, exactly as
`k8s/infra/policy-system/polaris/helm-repository.yaml` does. `rendered/` then works as for every other release.

Version: **v0.37.x** (v0.37.8 at the time of writing). v0.38 is a limited-availability release; v0.37 is the LTS line.

Four images reach the host and all four must carry a digest, because `require-image-digest` blocks them otherwise.
The chart and the syncer both build references as `registry/repository:tag`, so the digest goes on the tag, the way
`k8s/apps/gha-cache/helm-release.yaml` already does it:

| Value | Image | Why it is a host pod |
|---|---|---|
| `controlPlane.statefulSet.image` | `ghcr.io/loft-sh/vcluster-oss` | the control plane container |
| `controlPlane.distro.k8s.image` | `ghcr.io/loft-sh/kubernetes` | init container, copies the apiserver/controller-manager binaries |
| `controlPlane.coredns.deployment.image` | `registry.k8s.io/coredns/coredns:1.14.2` for Kubernetes 1.36 | CoreDNS is deployed *inside* the virtual cluster and synced out; the chart default has no registry and no digest |
| `sync.toHost.pods.rewriteHosts.initContainer.image` | `mirror.gcr.io/library/alpine:3.20` | injected by the syncer into every synced StatefulSet pod |

All four go in `mirrored-images.yaml` (`scripts/ci/check-mirror-lists.py` fails otherwise; it reads the flat `image:`
strings of `rendered/`, so the chart's split `registry`/`repository`/`tag` values are only caught through the
rendered output — check after the first render). `mirrored-helmcharts.yaml` gets the chart.

Use `vcluster-oss`, not the chart's default `vcluster-pro`. The pro build is the same binary with the licensed
features compiled in; the ones that matter here — **embedded etcd**, embedded CoreDNS, `policies.centralAdmission`,
`networking.resolveDNS` — are all pro. Running the OSS build makes that explicit instead of discovering it at
`helm upgrade` time.

### Values that are not the default

```yaml
controlPlane:
  distro:
    k8s:
      enabled: true          # the default distro; set it explicitly, it cannot be changed later
  backingStore:
    database:
      embedded:
        enabled: true        # sqlite via kine on the PVC. Embedded etcd is a pro feature
  statefulSet:
    security:                # rootless. CANNOT be turned on later: there is no migration path
      podSecurityContext:
        fsGroup: 12021
      containerSecurityContext:
        runAsUser: 12021
        runAsGroup: 12021
        runAsNonRoot: true
    persistence:
      volumeClaim:
        storageClass: lvm-fast
        size: 5Gi
  proxy:
    extraSANs:
      - edge.vcluster-edge
      - edge.vcluster-edge.svc
      - edge.vcluster-edge.svc.cluster.local
exportKubeConfig:
  server: https://edge.vcluster-edge.svc:443   # the default kubeconfig says localhost:8443
  additionalSecrets:
    - name: vcluster-edge-kubeconfig
      namespace: flux-system
      server: https://edge.vcluster-edge.svc:443
policies:
  resourceQuota:
    enabled: false           # the chart's defaults are count/pods 20 and limits.memory 40Gi
  limitRange:
    enabled: false           # and a 512Mi default memory limit, which would cap every runner
telemetry:
  enabled: false
```

The default of `resourceQuota.enabled` and `limitRange.enabled` is `auto`, and `auto` on both means neither is
created — but it is one unrelated change away from both appearing, and the defaults are the wrong size for runners.
Set them to `false` now and give them real numbers when the runners move.

Rootless is the one decision that cannot be revisited: there is no upgrade from a root vCluster to a rootless one.
Turn it on in the first deployment. With it the `vcluster-edge` namespace can be PSA `restricted` until something
inside needs more.

### Getting the kubeconfig to Flux

Flux reads `spec.kubeConfig.secretRef` from the Kustomization's **own** namespace. Every Kustomization in this repo
lives in `flux-system`, and that is where it needs to stay: `postBuild.substituteFrom` reads the `cluster-vars`
ConfigMap from the Kustomization's namespace, and `decryption.secretRef` reads `sops-age` from it. Moving the
Kustomization into `vcluster-edge` would mean duplicating both, including the age key. So the kubeconfig moves
instead, with `exportKubeConfig.additionalSecrets` above, plus a Role and RoleBinding in `flux-system` for the
vCluster ServiceAccount:

```yaml
rules:
  - apiGroups: [""]
    resources: [secrets]
    verbs: [create]
  - apiGroups: [""]
    resources: [secrets]
    resourceNames: [vcluster-edge-kubeconfig]
    verbs: [get, update, patch]
```

`create` cannot be restricted by name, so the syncer can create *new* Secrets in `flux-system`; it cannot read or
overwrite `sops-age`, because `get`, `update` and `patch` are pinned to the one name. If even that is unwanted, the
alternative is to leave the kubeconfig in `vc-edge` in its own namespace and pull it into `flux-system` with an
External Secrets `SecretStore` (Kubernetes provider) whose ServiceAccount can read that one Secret — the same
mechanism as `k8s/infra/secret-store/`, with the trust running the other way. Five objects instead of three lines;
worth it only if the `create` verb is the sticking point.

The secret's key is `config`, so the Kustomization needs `kubeConfig.secretRef.key: config`.

### Layout

```
k8s/apps/vcluster-edge/          host objects: namespace, OCIRepository, HelmRelease, rendered/,
                                 networkpolicy, rbac (the flux-system Role/RoleBinding)
k8s/vclusters/edge/              what runs *inside*: phase 1 the echo pod, later arc-runner and renovate
k8s/clusters/homelab/app-vcluster-edge.yaml    Kustomization, tier apps, dependsOn gitops-infra-post + app-controllers
k8s/clusters/homelab/vcluster-edge.yaml        Kustomization, kubeConfig.secretRef, dependsOn app-vcluster-edge (wait: true)
```

The second Kustomization needs `wait: true` on the first so the chart is installed and the kubeconfig Secret exists
before it runs; its `retryInterval` covers the gap on a cold cluster, like `renovate.yaml` does for its CRDs.

`k8s/vclusters/` is deliberately not under `k8s/apps/`: `scripts/kind/verify.sh` dry-runs the app directories against
the *host* API server, and manifests meant for a virtual cluster would fail against CRDs the host does not have. For
the same reason the `vcluster-edge` Kustomization must be suspended in kind — the apps tier already is, so keeping
the `gitops.homelab/tier: apps` label on both is enough.

### Network policy

`vcluster-edge` starts from the usual default deny. Beyond that:

| Endpoint | Direction | Peer |
|---|---|---|
| control plane | egress | `kube-dns`; `toEntities: [kube-apiserver]` (the syncer watches and writes the host API) |
| control plane | ingress | `flux-system` kustomize-controller and helm-controller on 443; pods of its own namespace on 443; `host`, `remote-node` for the kubelet probes |
| CoreDNS pod | ingress | pods of its own namespace on 53 |
| CoreDNS pod | egress | `kube-dns` on 53 (it forwards what it does not serve) |
| synced workloads | egress | per workload, as today — `toFQDNs` for the runners, never `world` (`deny-world-egress` applies here too) |

## Phase 1 — an echo pod

Everything above, plus `k8s/vclusters/edge/echo/`: a Namespace, a Deployment and a Service. Use
`mirror.gcr.io/nginxinc/nginx-unprivileged:1.31.7-alpine@sha256:...` — already in `mirrored-images.yaml` and already
used by `k8s/infra/trivy-system/vuln-policy-bundle/`, it runs as non-root and it satisfies the digest VAP on the host
without a new mirror entry.

Done when:

- `kubectl -n flux-system get kustomization vcluster-edge` is Ready.
- `kubectl --kubeconfig <(kubectl -n flux-system get secret vcluster-edge-kubeconfig -o jsonpath='{.data.config}' | base64 -d) get pod -A`
  shows the echo pod and the virtual CoreDNS.
- `kubectl -n vcluster-edge get pod` on the host shows the same pod under its rewritten name
  (`echo-<hash>-x-echo-x-edge`) and the CA bundle injected by Kyverno.
- `curl` from another pod in the virtual cluster reaches the Service by its virtual DNS name.

That last point is the real test: it proves the virtual CoreDNS, the service syncer and the network policy all work
together, which is what every later phase depends on.

## Phase 2 — the ARC runners

The runners are the reason for the whole exercise and the harder of the two moves.

- **Pod Security.** dind runners need `privileged`. The control plane does not. Either the whole `vcluster-edge`
  namespace becomes `privileged` (simple, and no worse than `arc-runners-system` today), or
  `sync.toHost.namespaces.enabled: true` makes the syncer create one host namespace per virtual namespace, so the
  runners get a `privileged` namespace and the control plane keeps `restricted`. Prefer the second; it also keeps
  the Cilium policies per workload instead of one bucket.
- **The egress allowlist moves with them.** `k8s/apps/arc-runner/networkpolicy.yaml` is ~80 FQDNs. It has to exist
  for the *host* namespace the runner pods land in. This is a copy, not a reference, and it is the single largest
  piece of work in the phase.
- **Everything the runners talk to needs its ingress updated**: the zot policy in `registry-system`, the cache
  server in `gha-cache-system`, the fileserver in `fileserver-system` all select
  `k8s:io.kubernetes.pod.namespace: arc-runners-system` today.
- **Services in the host that the runners need** (zot, gha-cache, the fileserver) do not resolve inside the virtual
  cluster. Use `networking.replicateServices.fromHost` to project each one in under a virtual name, rather than
  `networking.advanced.fallbackHostCluster`, which opens host DNS wholesale.
- **Storage.** `lvm-fast` and `juicefs` StorageClasses are synced from the host (`sync.fromHost.storageClasses: auto`),
  and PVCs are synced out, so the per-runner volumes and the shared JuiceFS caches work unchanged. The node-local
  `WaitForFirstConsumer` behaviour is the host's and does not change.
- **Monitoring regresses.** Synced pods carry rewritten names (`<name>-x-<virtual ns>-x-edge`). Every PodMonitor
  selector, PrometheusRule and dashboard that names a runner pod needs rechecking, and alert text gets uglier.
  `integrations.metricsServer` re-exposes the host metrics-server inside, which is what ARC's own scaling does not
  need but `kubectl top` does.
- **The GitHub App credential** is a SOPS Secret applied by the `vcluster-edge` Kustomization: decryption happens in
  kustomize-controller in `flux-system` before the apply, so this works with no extra plumbing.

Move one scale set first — `arc-light-talos-gitops` has no dind, no privileges and no hostPath, so it tests the whole
path without the PSA question. `arc-scan-talos-gitops` and the bootc sets come after.

## Phase 3 — Renovate

Renovate is less traffic but more dependencies: `k8s/apps/controllers/renovate-operator/README.md` lists a Valkey
cluster (a `ValkeyCluster` CRD served by an operator in `valkey-operator-system`), a cert-manager `Certificate`, two
`ExternalSecret`s and a Garage bucket.

- `integrations.externalSecrets` and `integrations.certManager` bridge the host operators into the virtual cluster:
  `ExternalSecret`s and `Certificate`s created inside are synced out and reconciled by the host controllers, and the
  host's `ClusterSecretStore`/`ClusterIssuer` are synced in. `secret-store`'s `conditions` list then needs the host
  namespace the synced ExternalSecrets land in.
- The Valkey operator has no such integration. Either install it inside the virtual cluster as well (it is a small
  HelmRelease, and the `vcluster-edge` Kustomization can install HelmReleases because helm-controller honours the
  same `kubeConfig`), or keep the Valkey cluster on the host and project its Service in with
  `replicateServices.fromHost`. The second keeps one Valkey for Renovate and zot, as today.
- The operator UI is exposed through the Omni service exposer, which reads an annotation on a **host** Service.
  Service annotations are synced out, so this should survive, but verify it rather than assume it.

## Risks and open questions

- **The control plane is a single pod on a single node.** The PVC is `lvm-fast`, so node-local: draining that node
  takes the virtual API server down, and while it is down nothing schedules in the virtual cluster — already-running
  runner pods keep running, new jobs do not start. HA replicas need embedded or external etcd; embedded is pro, so
  the options are three replicas against an external etcd, or accepting the restart window. For CI, accepting it is
  probably right, but it is a real difference from today.
- **The sqlite backing store** lives on that PVC with no backup. Losing it loses the virtual cluster's objects —
  recoverable, because Flux re-applies all of them, but the recovery is "delete the PVC and let Flux refill it", and
  that must be written down before it is needed.
- **Two Flux trees, one source.** Both Kustomizations read the same signed OCI artifact, so there is no second
  publish path, but a failure in the virtual tree is one more thing to notice. The existing
  `ControllerReconcileFailing` alerts cover Kustomizations, including these.
- **Polaris.** The rendered vCluster StatefulSet has to score 100 or get an exemption in
  `k8s/infra/policy-system/polaris/helm-release.yaml`, with the reason written next to it, like every other exemption.
- **Renovate on the chart.** The OCIRepository tag, its digest, the four image pins and the `mirrored-*.yaml` lines
  must all move together, the way the other mirrored charts do.
- **Upgrades.** `controlPlane.distro.k8s.version` must not be set when the digest lives on `image.tag`; the chart
  prefers `version` and would drop the digest.
