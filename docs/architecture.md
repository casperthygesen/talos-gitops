# Architecture

A four-node Talos Linux homelab cluster (three control-plane nodes and one worker), managed with Flux Operator, Cilium and SOPS/age. Talos itself is managed through Omni. Everything else is declared under `k8s/` and applied by Flux.

Detail lives in the other docs: machines in `docs/hardware.md`, storage in `docs/storage.md`, image pulls in `docs/registry-mirrors.md`, exposure and policy in `docs/security.md`, runners in `docs/runners.md`.

## Overview

```mermaid
flowchart TB
    subgraph ext["Outside the cluster"]
        gh["GitHub<br/>repo, PRs, Actions, ghcr.io"]
        cf["Cloudflare<br/>tunnel, Access, R2"]
        omni["Omni<br/>Talos management"]
        up["Upstream registries"]
        lan["LAN clients<br/>192.168.1.0/24"]
    end

    subgraph cluster["Talos cluster, Cilium CNI (kube-proxy replaced), default-deny network policies"]
        subgraph nodes["3 control-plane nodes + 1 worker<br/>(control planes are untainted, all run workloads)"]
            n1["talos-11a-esj<br/>rack 0"]
            n2["talos-vt2-qp8<br/>rack 1"]
            n3["talos-tba-msi<br/>rack 2"]
            n4["talos-2jc-qux<br/>rack 3"]
        end

        subgraph gitops["flux-system"]
            flux["Flux Operator<br/>source, kustomize, helm,<br/>notification controllers"]
            hook["webhook-receiver"]
        end

        subgraph infra["Infra tier (k8s/infra)"]
            net["Cilium, CoreDNS, MetalLB,<br/>external-dns"]
            ing["Traefik + cloudflared"]
            sec["cert-manager, trust-manager,<br/>External Secrets, secret-store"]
            pol["Kyverno, image policies,<br/>Polaris, Trivy, Dependency-Track"]
            reg["registry-system<br/>zot, Spegel, Garage, Valkey"]
            obs["kube-prometheus-stack,<br/>metrics-server, Reloader"]
            stor["OpenEBS LVM,<br/>CloudNativePG operator"]
            kv["KubeVirt + CDI"]
        end

        subgraph apps["App tier (k8s/apps)"]
            ci["arc-runner + ARC,<br/>gha-cache, renovate, fileserver"]
            jfs["juicefs-system<br/>JuiceFS, Garage, PostgreSQL"]
            gar["garage-system<br/>shared S3"]
            cs["claude-system<br/>cockpit, urlshare, jobs, elevate"]
            hp["harper-pad"]
            ag["adguard"]
            mq["shelly-mqtt"]
        end

        vms["VirtualMachines (k8s/virtualmachines)<br/>claude-vm, homeserver-vm"]
    end

    gh -->|"signed manifests artifact"| flux
    cf ==>|"outbound tunnel"| ing
    lan -->|"MetalLB L2"| net
    omni --- nodes
    flux --> infra
    flux --> apps
    flux --> vms
    reg -->|"cache miss"| up
```

Three nodes are control plane and one is a worker. The control planes have no taints, so every node schedules workloads. `patches/13-lb-node-labels.yaml` removes the label that keeps MetalLB speakers off control-plane nodes. `topology.homelab/rack` labels (`patches/19-22`) are the topology key for spreading replicas.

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
- Encrypted secrets are `*.enc.yaml` (SOPS, age). Random secrets are generated in the cluster by External Secrets into `secret-store`.

### Reconcile order

Each box is a Flux Kustomization in `k8s/clusters/homelab/`; an arrow means `dependsOn`.

```mermaid
flowchart LR
    boot["gitops-infra-bootstrap<br/>namespaces, Flux Operator chart,<br/>Prometheus Operator CRDs"] --> ctrl["gitops-infra-controllers<br/>cert-manager, trust-manager, CNPG,<br/>External Secrets, Traefik,<br/>MetalLB, Valkey operator"]
    ctrl --> cil["gitops-infra-cilium"]
    ctrl --> leaf["openebs-system, flux-system, coredns,<br/>policy-system, registry-system,<br/>reloader, kube-prometheus-stack,<br/>external-dns, metrics-server"]
    ctrl --> ss["secret-store"]
    ctrl --> pol["kyverno, then image-policies,<br/>then kubevirt"]
    cil --> post["gitops-infra-post<br/>Cilium and MetalLB pools,<br/>registry and KubeVirt config"]
    leaf --> post
    ss --> post
    pol --> post
    post --> pw["gitops-infra-post-workloads<br/>CNPG clusters, ingress routes"]
    post --> appc["app-controllers<br/>ARC, Renovate operator"]
    appc --> apps["app-* and renovate<br/>(garage-system, juicefs-system, arc-runner,<br/>claude-system, harper-pad, adguard, ...)"]
    post --> vm["virtualmachines"]
```

Cilium is installed by hand first (`readme.md`, Bootstrap) because the cluster has no CNI and no kube-proxy until then; Flux then takes it over.

## Storage

Two tiers, detailed in `docs/storage.md`:

```mermaid
flowchart TB
    fast["vg-fast<br/>NVMe, all 4 nodes"] --> lf["lvm-fast (default)<br/>RWO, node-local"]
    bulk["vg-bulk<br/>SATA or USB disk, 3 nodes"] --> lb["lvm-bulk<br/>RWO, node-local"]
    lf --> db["PostgreSQL (CNPG), Prometheus,<br/>zot Garage, runner scratch"]
    lf --> meta["juicefs-meta-db x3"]
    lb --> g["JuiceFS Garage x3"]
    meta --> jfs["StorageClass juicefs<br/>RWX, FUSE mount pod per node"]
    g --> jfs
    jfs --> runners["runner caches,<br/>gha-cache"]
    lf --> gs["garage-system x3<br/>buckets renovate, urlshare, fileserver"]
```

There are three separate Garage clusters (registry images, JuiceFS blocks, app buckets) so an outage or upgrade of one does not touch the others.

## Reaching the cluster

| From | Path | Where it is defined |
|---|---|---|
| Internet | Cloudflare (Access) → outbound tunnel from the `cloudflared` sidecar → Traefik `:8000` → IngressRoutes (Dependency-Track, harper-pad sync, flux-hook) | `k8s/infra/controllers/ingress-system/`, `docs/security.md` |
| LAN | MetalLB L2 pool `192.168.1.221-254`, addresses assigned explicitly (zot `.240`, shelly-mqtt `.241`, Dependency-Track `.242`, Prometheus `.243`, upgrade listener `.244`, urlshare `.245`, VM SSH `.246` and `.247`, AdGuard `.253`) | `k8s/infra/post/metallb/` |
| Operators | Omni service exposer (`claude-elevate`, break-glass RBAC) and `kubectl`/`talosctl` through Omni | `docs/security.md` |
| Nodes pulling images | containerd → Spegel on the other nodes → zot `.240` → upstream registries | `docs/registry-mirrors.md` |

Egress is an allowlist per namespace (kube-dns, `toFQDNs`), except the VMs and a few named pods (`docs/security.md`).

## Where things live

| Path | Content |
|---|---|
| `k8s/clusters/homelab/` | FluxInstance and one Flux Kustomization per infra or app directory, with `dependsOn` |
| `k8s/infra/` | Platform: networking, storage, certificates, secrets, registry, policy, monitoring, KubeVirt |
| `k8s/apps/` | Workloads: CI runners, JuiceFS, shared Garage, claude-system, harper-pad, AdGuard, shelly-mqtt, fileserver |
| `k8s/virtualmachines/` | `claude-vm` and `homeserver-vm` (KubeVirt) |
| `patches/` | Talos machine config patches applied in Omni (CNI, KubePrism, hostDNS, Spegel, zot mirrors, LVM, racks) |
| `images/`, `vex/`, `scripts/` | Container images built here, VEX statements, CI and helper scripts |
