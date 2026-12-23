# Architecture

A four-node Talos Linux homelab cluster (three control-plane nodes and one worker), managed with Flux Operator, Cilium and SOPS/age. Talos itself is managed through Omni. Everything else is declared under `k8s/` and applied by Flux.

Detail lives in the other docs: machines in `docs/hardware.md`, storage in `docs/storage.md`, image pulls in `docs/registry-mirrors.md`, exposure and policy in `docs/security.md`, runners in `docs/runners.md`.

## Overview

![Cluster architecture](architecture.svg)

Both VMs (`k8s/virtualmachines/`) are bootc images. `claude-vm` filters its own egress through a gateway inside the VM (nftables by UID, dnsmasq and iron-proxy; see the `homeserver-bootc` docs). `homeserver-vm` is managed by hand over SSH and has no gateway.

Three nodes are control plane and `talos-2jc-qux` is the worker. The control planes have no taints, so every node schedules workloads. `patches/homelab/cluster/lb-node-labels.yaml` removes the label that keeps MetalLB speakers off control-plane nodes. `topology.homelab/rack` labels (`patches/homelab/nodes/*/rack.yaml`) are the topology key for spreading replicas.

## How a change reaches the cluster

Flux does not read Git. A merge to `main` publishes `k8s/` as a cosign-signed OCI artifact, and Flux pulls that.

```mermaid
flowchart LR
    pr["PR to main<br/>code-owner approval"] --> main["main"]
    main --> pub["publish-manifests workflow<br/>flux push artifact + cosign"]
    pub --> oci["ghcr.io/casperthygesen/<br/>manifests/talos-gitops:latest"]
    oci -->|"webhook triggers a pull,<br/>10 min poll as fallback"| src["source-controller<br/>verifies signature"]
    src --> kc["kustomize-controller<br/>decrypts *.enc.yaml with sops-age"]
    kc --> api["Kubernetes API"]
    kc --> hc["helm-controller<br/>HelmReleases"]
    ren["Renovate"] -->|"version bump PRs"| pr
```

- Pull requests and the kind cluster (`docs/kind.md`) use a local registry and never publish.
- Encrypted secrets are `*.enc.yaml` (SOPS, age). Random secrets are generated in the cluster by External Secrets into `secret-store-system`.

### Reconcile order

Each box is a Flux Kustomization in `k8s/clusters/homelab/`; an arrow means `dependsOn`.

```mermaid
flowchart LR
    boot["gitops-infra-bootstrap<br/>namespaces, Flux Operator chart,<br/>Prometheus Operator CRDs"] --> ctrl["gitops-infra-controllers<br/>cert-manager, trust-manager, CNPG,<br/>External Secrets, Traefik,<br/>MetalLB, Valkey operator"]
    ctrl --> cil["cilium"]
    ctrl --> leaf["openebs-system, flux-system, coredns,<br/>metrics-server, registry-system"]
    ctrl --> ss["secret-store-system"]
    ctrl --> polsys["policy-system"]
    polsys --> kyv["kyverno"] --> imgp["image-policies"] --> kv["kubevirt"]
    ctrl --> free["reloader, victoria-metrics"]
    ss --> sec["trivy-system,<br/>dependency-track-system"]
    cil --> post["gitops-infra-post<br/>Cilium and MetalLB pools,<br/>registry and KubeVirt config"]
    leaf --> post
    ss --> post
    polsys --> post
    kv --> post
    post --> kp["kyverno-policies<br/>(also after kyverno)"]
    post --> pw["post-workloads<br/>Dependency-Track DB, ingress routes<br/>(also after flux-system and<br/>dependency-track-system)"]
    post --> appc["app-controllers<br/>ARC, Renovate operator"]
    appc --> apps["app-* and renovate<br/>(garage-system, juicefs-system, arc-runner,<br/>claude-system, cockpit-system, agents-helpers, harper-pad, adguard, ...)"]
    post --> vm["virtualmachines<br/>(also after kubevirt)"]
```

Cilium is installed by hand first (`readme.md`, Bootstrap) because the cluster has no CNI and no kube-proxy until then; Flux then takes it over.

## Storage

Two tiers, detailed in `docs/storage.md`:

```mermaid
flowchart TB
    fast["vg-fast<br/>NVMe, all 4 nodes"] --> lf["lvm-fast (default)<br/>RWO, node-local"]
    bulk["vg-bulk<br/>SATA or USB disk, 3 nodes"] --> lb["lvm-bulk<br/>RWO, node-local"]
    lf --> db["PostgreSQL (CNPG), VictoriaMetrics,<br/>zot Garage, runner scratch"]
    lf --> meta["juicefs-meta-db x3"]
    lb -->|"2 of 3 volumes"| g["JuiceFS Garage x3"]
    lf -->|"1 of 3, temporary"| g
    meta --> jfs["StorageClass juicefs<br/>RWX, FUSE mount pod per node"]
    g --> jfs
    jfs --> runners["runner caches,<br/>gha-cache"]
    lf --> gs["garage-system x3<br/>buckets renovate, urlshare, fileserver"]
```

There are three separate Garage clusters (registry images, JuiceFS blocks, app buckets) so an outage or upgrade of one does not touch the others.

## Reaching the cluster

| From | Path | Where it is defined |
|---|---|---|
| Internet | Cloudflare (Access) → outbound tunnel from `cloudflared` (`ingress-tunnel-system`) → Traefik `:80` (`ingress-system`) → IngressRoutes (Dependency-Track, harper-pad sync, flux-hook) | `k8s/infra/controllers/ingress-system/`, `k8s/infra/ingress-tunnel-system/`, `docs/security.md` |
| LAN | MetalLB L2 pool `192.168.1.221-254`, addresses assigned explicitly (zot `.240`, shelly-mqtt `.241`, VMSingle `.243`, upgrade listener `.244`, urlshare `.245`, VM SSH `.246` and `.247`, Garage S3 `.248`, Renovate job cache `.249`, gha-cache `.250`, AdGuard `.253`) | `k8s/infra/post/metallb/` |
| Operators | Omni service exposer (`claude-elevate`, break-glass RBAC) and `kubectl`/`talosctl` through Omni | `docs/security.md` |
| Nodes pulling images | containerd → Spegel on the other nodes → zot `.240` → upstream registries | `docs/registry-mirrors.md` |

Egress is an allowlist per namespace (kube-dns, `toFQDNs`), except the VMs and a few named pods (`docs/security.md`).

## Where things live

| Path | Content |
|---|---|
| `k8s/clusters/homelab/` | FluxInstance and one Flux Kustomization per infra or app directory, with `dependsOn` |
| `k8s/infra/` | Platform: networking, storage, certificates, secrets, registry, policy, monitoring, KubeVirt |
| `k8s/apps/` | Workloads: CI runners, JuiceFS, shared Garage, claude-system, cockpit-system, agents-helpers, harper-pad, AdGuard, shelly-mqtt, fileserver |
| `k8s/virtualmachines/` | `claude-vm`, `homeserver-vm`, `talos-runner-vm`, `bootc-mirror-runner-vm`, `bootc-build-runner-vm` and `bootc-private-runner-vm` (KubeVirt) |
| `patches/` | Talos machine config patches applied in Omni (CNI, KubePrism, hostDNS, Spegel, zot mirrors, LVM, racks, CRI device ownership) |
| `images/`, `vex/`, `scripts/` | Container images built here, VEX statements, CI and helper scripts |
