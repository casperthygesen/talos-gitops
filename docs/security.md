# Security posture

Facts for judging whether a vulnerability is exploitable here (Dependency-Track VEX, Trivy findings). Read from the manifests; paths are named, so read them for detail. What lives in Cloudflare, GitHub, Omni or the router is *outside the repo*.

## Cluster

- Three control-plane nodes and one worker, `talos-2jc-qux` (`docs/hardware.md`); the control planes have no taints, so all four run workloads. Talos through Omni. Cilium replaces the CNI and kube-proxy; KubePrism and hostDNS are on.
- `UserNamespacesSupport` is on (`patches/homelab/cluster/feature-gate.yaml`) but no pod sets `hostUsers: false` (Cilium sets `true`): container UIDs are host UIDs.
- Flux reconciles the signed manifests artifact that `main` publishes (`docs/architecture.md`), with cluster-admin (`cluster.multitenant: false`). `main` needs a PR with a code-owner approval (`docs/branch-protection.md`, *outside the repo*).

## Reachability

### Internet

Only through a Cloudflare tunnel (outbound `cloudflared` in `ingress-tunnel-system`, which holds the tunnel token and forwards to the Traefik Service). Traefik runs in `ingress-system` (zone `edge`, no Secrets, namespaced RBAC, watching only its own namespace) and serves plain HTTP on `:8000`; its network policy admits only the cloudflared pods, so isolation is the policy, not a loopback bind. Routes reach the apps through ExternalName Services; the apps' policies admit Traefik. `kubernetesCRD` provider only, no dashboard, access logs off. Routes: `k8s/infra/post-workloads/ingress-system/`. Middlewares (rate limit, body size, headers) sit next to them.

| Hostname | Routed to | Control in front |
|---|---|---|
| `dtrack.portableinfo.cloud` | Dependency-Track frontend and api-server | Cloudflare Access (*outside the repo*), then Dependency-Track login or API key |
| `harper-sync.portableinfo.cloud` | `harper-pad-sync` (`harper-pad-sync-system`, zone `edge`) | Traefik middlewares; DPoP proof |
| `flux-hook.portableinfo.cloud` | `webhook-receiver` of the notification-controller in `flux-hook-system` (zone `edge`), `/hook/` only | No Access by design. GitHub HMAC, rate limit per `Cf-Connecting-Ip` |
| harper-pad admin | `harper-pad-admin` (`harper-pad-admin-system`, zone `edge`), own sidecar | Cloudflare Access with OIDC (*outside the repo*). No Service, no Traefik route |
| `shared-files.portableinfo.cloud` | R2 bucket, not the cluster | Public downloads |

### LAN (192.168.1.0/24)

MetalLB L2 pool `192.168.1.221-254`, `autoAssign: false`. Cilium LB-IPAM and L2 announcements are off.

| Address | Service | Admitted by the network policy |
|---|---|---|
| `.240` | zot registry, 5000 TLS (internal CA), client certificates (mTLS) | `world`, host, remote-node, kube-apiserver. Anonymous clients read; writes need the identity `signer`, `mirror` or `build`; `mirror` can only add tags (`create`), and overwrite only the two Trivy database repositories and `ghcr.io/casperthygesen/manifests/**` (`update`), so a hostile pull request on a mirror runner cannot replace a mirrored image tag |
| `.241` | Mosquitto (shelly-mqtt), 8883 mTLS | The IoT network `192.168.7.0/24`; client certificate and topic ACL (`k8s/apps/shelly-mqtt/`) |
| `.221` | Volumes page (`<name>-lb`), 80 HTTP, for the Raspberry Pi kiosk | `192.168.1.0/24` (`externalTrafficPolicy: Local` keeps the client address). Read-only page, no authentication: the address is the control |
| `.222` | Claude usage page (`<name>-lb`), 80 HTTP, for the Raspberry Pi kiosk | `192.168.1.0/24` (`externalTrafficPolicy: Local` keeps the client address). Read-only page, no authentication: the address is the control |
| `.223` | Registry page (`<name>-lb`), 80 HTTP, for the Raspberry Pi kiosk | `192.168.1.0/24` (`externalTrafficPolicy: Local` keeps the client address). Read-only page, no authentication: the address is the control |
| `.224` | Trivy page (`<name>-lb`), 80 HTTP, for the Raspberry Pi kiosk | `192.168.1.0/24` (`externalTrafficPolicy: Local` keeps the client address). Read-only page, no authentication: the address is the control |
| `.225` | Zones page (`<name>-lb`), 80 HTTP, for the Raspberry Pi kiosk | `192.168.1.0/24` (`externalTrafficPolicy: Local` keeps the client address). Read-only page, no authentication: the address is the control |
| `.226` | Garage (JuiceFS) page (`<name>-lb`), 80 HTTP, for the Raspberry Pi kiosk | `192.168.1.0/24` (`externalTrafficPolicy: Local` keeps the client address). Read-only page, no authentication: the address is the control |
| `.227` | Garage (shared) page (`<name>-lb`), 80 HTTP, for the Raspberry Pi kiosk | `192.168.1.0/24` (`externalTrafficPolicy: Local` keeps the client address). Read-only page, no authentication: the address is the control |
| `.242` | Cockpit page (`<name>-lb`), 80 HTTP, for the Raspberry Pi kiosk | `192.168.1.6-200` (the DHCP range and the kiosk; `externalTrafficPolicy: Local` keeps the client address). Read-only page, no authentication: the address is the control |
| `.243` | VMSingle (OTLP ingest and query API), 80 HTTP | `192.168.1.0/24`. Whole HTTP API including series deletion, no authentication |
| `.244` | `vm-upgrade` poll listener, 80 HTTP | The two VM pods, host, remote-node. VM API paths need the per-VM token (*Virtual machines*), else 401; `/healthz` needs none |
| `.245` | `urlshare` API, 80 | `192.168.1.0/24` |
| `.246` / `.247` | SSH to `claude-vm` / `homeserver-vm` | `192.168.1.0/24` |
| `.248` | Garage S3 API, 3900 HTTP | The VM `talos-runner-vm` and the app pods; S3 key per bucket |
| `.249` | Renovate job cache (Valkey), 6379 TLS (internal CA, IP SAN) | The VM `talos-runner-vm`; ACL user `renovate-isolated` and password |
| `.250` | gha-cache (Actions cache protocol), 3000 HTTP | Pods of `arc-runners-system`, runner VMs there by their own egress rule; the job's Actions token, verified against GitHub's keys |
| `.253` | AdGuard Home DNS, 53, 853, 443 | `world`, `cluster` |

Host-network pods listen on node addresses and no pod policy covers them; node-exporter serves plain HTTP on `<node IP>:9100`. LAN reach to node addresses is the router's call (*outside the repo*).
Policies: Cilium policies (`CiliumNetworkPolicy`, never plain `NetworkPolicy`), in `networkpolicy.yaml` or `ciliumnetworkpolicy.yaml` next to each workload.

### Omni service exposer

Services annotated `omni-kube-service-exposer.sidero.dev/*` (grep for it) are published by Omni's exposer on the host network (traffic arrives as `host` or `remote-node`). Access control is Omni's login (*outside the repo*). `claude-elevate` is one of them and grants break-glass RBAC; `jobs` runs CronJobs now.

A page that exposes a write is split in two. The exposed pod serves the HTML and forwards a few fixed requests; it holds no credential for the thing it changes and has no route to the API server. A second pod that nobody exposes holds the credential and checks every request itself. The Registry delete page is built this way (`registry-admin-ui-system` and `registry-admin-system`, `k8s/apps/registry-admin-system/README.md`); a page that reads cluster data needs API rights of its own and stays `core`.

## Network

- Cilium enforces policy on every endpoint, with WireGuard. No `hostFirewall`. The egress gateway (`k8s/infra/post/cilium/ciliumegressgatewaypolicy.yaml`) gives the zones `agents`, `edge`, `egress` and `workstation` the source addresses 192.168.1.218 and .219; `core` leaves from the address of its node. The Deployment `kube-system/egress-gateway-ready` watches the gateway nodes and removes the ready label from one that is cordoned or not Ready, and sets it again after 120 s of Ready, so the policy moves its pods to the other gateway. With no eligible gateway the labels stay. The CronJob `egress-test-system/egress-test` calls an echo server on the LAN (`docs/egress-echo-pi/`) and fails unless the address it sees is a gateway address; it pushes the result to VMSingle (`POST /api/v1/import/prometheus` only) for the Zones page.
- Not endpoints, so no policy: Cilium, MetalLB speaker, node-exporter, Omni exposer, control-plane static pods.
- Namespaces start from default deny (`endpointSelector: {}`) plus per-workload allows. Own shapes: `kube-system`, `flux-system`, `harper-pad-system`.
- Egress is an allowlist (kube-dns, the API where needed, `toFQDNs`), except:
  - `claude-vm`, `homeserver-vm`, CDI importer pods: any destination. `claude-vm`'s own gateway (*outside the repo*) limits the agent users to a host list; `homeserver-vm` has none.
  - `talos-runner-vm` has `toFQDNs` only: its guest asks the LAN router for DNS and Cilium's DNS proxy sits in front of it (a guest on the kube-dns ClusterIP gets no answers).
  - `urlshare`: any public address on TCP 80 and 443. `harper-pad-admin`: any public address on 7844 and 443.
  - `arc-runners-system`: about 80 named hosts (GitHub, registries, package hosts, mirrors, Sigstore).
- Ingress from outside the pod network is per policy: `world` (zot, Dependency-Track api-server, AdGuard), `host` and `remote-node` (exposer, kubelet probes, some node-to-pod flows), `kube-apiserver` (webhooks), `192.168.1.0/24` (VMSingle, `urlshare`, VM SSH).

## Zones

Every namespace carries `portableinfo.cloud/zone`. Network policy selects it as `io.cilium.k8s.namespace.labels.portableinfo.cloud/zone`, not as a pod label, which anyone who can create a pod could set.

### Purpose

A zone is a trust level. It says how much damage a compromise of the workload does, what the workload may reach and who may reach it. It is not a measure of whether something can be reached at all: a workload that the cluster or the operator reaches is not `edge` for that reason.

- `core` holds state, Secrets and the control plane. It is trusted, so nothing untrusted talks to it and it parses no untrusted data. The end state is no internet path in either direction.
- `edge` receives input from networks that are not trusted (the internet, IoT devices and other untrusted LAN clients) or fetches and parses untrusted internet data. It is assumed compromised: it holds only what it needs, and the blast radius is limited by narrow flows. A service that IoT devices talk to is `edge` even with no internet-facing port.
- `egress` is trusted like `core` but may reach the internet, because it holds long-lived credentials (the image signer, the GitHub token minters). It runs no CI or other arbitrary code, accepts nothing from outside the cluster and hands finished results inward.
- `agents` and `workstation` are their own kinds: agent workloads, and hand-managed VMs.

Principles that follow from this:

- **What is exposed holds nothing.** A page that people reach through the exposer parses what it is sent. When it holds no credential for what it changes, no ServiceAccount token and has no route to the API server, it runs as `edge`, so a break-in stays small; its network policy names the pods it reaches. A page that needs API rights of its own stays `core`.
- **What holds a credential is not exposed.** The pod with the certificate, token or right to change state has no exposer annotation, no LoadBalancer and an ingress rule for one caller. It lives in its own namespace, so no other pod shares its Secrets or ServiceAccounts.
- **The callee checks, not the caller.** `core` accepts a call from `edge` when it is narrow: one port, one caller, fixed requests. The `core` side validates input, the time-limited grant and every guard on each request, because a caller in `edge` is assumed compromised. A call that only a network policy authenticates is written down as such, since the compromised caller is the legitimate one.
- **A grant is checked where the credential is.** A break-glass switch (an Elevate tier) is read by the pod that holds the credential, never by the exposed one.

To place a workload, ask in this order:

1. Does an untrusted party connect to it, or does it parse untrusted data? Then it is `edge`.
2. Does it hold long-lived credentials and need the internet? Then it is `egress`, and it runs no code from outside.
3. Otherwise it is `core`. If a `core` workload needs the internet, split the internet-facing part into `edge` or `egress` and move the result inward: `fileserver` (core) and `fileserver-sync` (egress), or `dependency-track-system` (edge) and `dependency-track-jobs-system` (egress).

Flows between zones follow trust. `core` may accept a call from `edge` only when it is narrow: authenticated, one port, least privilege (the fileserver upload API takes private-only writes from edge runners).

| Zone | Namespaces | Meaning |
|---|---|---|
| `core` | `cockpit-system` and everything not listed below | Platform, state and the control plane |
| `agents` | `claude-system`, `agents-helpers-system`, `claude-vm-system` | Agent workloads and the helpers of the agent that reach the internet |
| `workstation` | `homeserver-vm-system`, `dns-spike-system` | Hand-managed VMs |
| `edge` | `arc-controller-system`, `arc-runners-system` (this cluster and `homelab-runners`), `ingress-system`, `ingress-tunnel-system`, `harper-pad-admin-system`, `harper-pad-sync-system`, `flux-hook-system`, `flux-web-system`, `registry-admin-ui-system`, `fileserver-admin-ui-system`, `cockpit-pages-system`, `dependency-track-system`, `gha-cache-system`, `renovate-system`, `adguard-system`, `shelly-mqtt-system` | Workloads exposed to untrusted networks (the internet, IoT devices), treated as compromised. They run in this cluster or in another |
| `egress` | `external-secrets-system`, `github-tokens-system`, `mirror-signer-system`, `dependency-track-jobs-system`, `arc-controller-system` (this cluster), `egress-test-system`, `electricity-price-system` | Trusted like `core` but allowed to reach the internet: the External Secrets controller (cluster-wide Secret access, calls `api.github.com`) and the image signer. Runs no CI or other arbitrary code, reaches only the hosts it needs and hands finished results inward. Namespaces of the core cluster |

- `claude-system` holds `claude-rc` only; the status and break-glass pages (`elevate-api` and `jobs-api`, which create Jobs and read logs cluster-wide) are in `cockpit-system`, with `registry-config` and `zones-api`, which read the retention rules of zot's ConfigMap and the cluster for the Registry and Zones pages. The Usage, Volumes, Trivy, Garage, Registry, Zones, Polaris, Run jobs and Elevate pages (Run jobs and Elevate forward to `jobs-api` and `elevate-api`) are in `cockpit-pages-system` (`edge`): no ServiceAccount token, no write right, and only Trivy and the Garage pages hold a key, each limited to read calls (Dependency-Track team `cockpit-reader`; Garage admin tokens scoped to the health, status and worker read calls). The Registry delete page is split: the exposed page (`registry-admin-ui-system`, `edge`) holds no credential, and the API behind it (`registry-admin-system`, `core`, never exposed) holds the zot identity that can delete. `agents-helpers-system` holds `urlshare`, `cockpit` and `vm-upgrade`, which reach the internet. Elevate writes its tokens into a Secret in `claude-system`; that is the one write from `core` into `agents`. The Polaris dashboard stays in `core` and is not exposed: the `polaris-refresh` Job writes the score and the failing checks into the ConfigMap `polaris-report` of `cockpit-pages-system` (a write from `core` into `edge`; `get` and `patch` on that one name), so the Polaris page calls nothing.
- The VAP `require-namespace-zone` (`k8s/infra/policy-system/`) requires one of the five values on a namespace and rejects removing it. No namespace is exempt: `default` and `kube-*` are labelled `core` by `k8s/infra/bootstrap/system-namespaces/` (prune off), `flux-system` by the FluxInstance patch and `cilium-secrets` by the Cilium values. The VAP lets an existing namespace without the label be updated without it, so a leftover one still works until it is labelled or deleted.
- The Polaris check `namespaceZoneLabel` applies the same rule to the manifests in CI and to namespaces that already exist, which the VAP does not re-check.
- Polaris `nonCoreNamespaceNotPrivileged`: a namespace outside `core` enforces `baseline` or `restricted`, never `privileged`.
- Kyverno `core-no-internet-egress` (warn and audit): a `core` namespace's Cilium or Kubernetes network policy must not allow FQDNs, `world`, `all` or a public CIDR. The warnings are the list of workloads left to move; the policy turns to Deny when the list is empty. The one exception, written into the policy: the `kube-system` CoreDNS (`kube-system-coredns`) forwards to `1.1.1.1`, because the cluster has no other resolver for names outside it.
- Kyverno `edge-no-api-access`, `edge-restricted-psa`, `edge-no-broad-rbac`, `edge-no-wide-cidr-egress` and `edge-no-service-account-token` (warn and audit) check an `edge` namespace: no egress to the API server, nodes or the whole cluster, the `restricted` Pod Security level (`adguard-system` and `arc-runners-system` excepted), no Role that reads every Secret and no RoleBinding to `cluster-admin`, `admin` or `edit`, no `/0` CIDR egress, and no ServiceAccount token unless a pod asks for it. They see only the object and its own namespace, so a ClusterRoleBinding, or a RoleBinding elsewhere that names an edge ServiceAccount, is not checked. The warnings are the list of edge workloads to review. Kyverno `edge-traefik-edge-only` (warn and audit) checks that the `traefik` policy in `ingress-system` names only pods in a namespace of zone `edge`, its own namespace and CoreDNS, reading the zone from the target Namespace label. Kyverno `edge-core-targets` (warn and audit) lets any edge CiliumNetworkPolicy name a pod in a core namespace only if the target is on the list in the policy (CoreDNS, the Harper Pad database, zot, fileserver, Garage, VMSingle, the Trivy server and policy bundle, `vm-upgrade`, `registry-admin-api` for `registry-admin-ui-system` only); a new edge to core call is added there with the reason. Allowed because they cannot work without it: a network policy that selects CloudNativePG pods, the `traefik` policy, the `notification-controller` policy in `flux-hook-system` and the `flux-web` policy in `flux-web-system` may reach the API server (those pods also get a ServiceAccount token), the ARC `*-gha-rs-manager` Role and the `traefik` Role in `ingress-system` may read Secrets.
- Caller identity of edge-to-core calls: the network policy is not the only control. `zones-api` and `registry-config` (`k8s/apps/cockpit-system/`) accept a call only with a ServiceAccount token that the kubelet projects into the page pod for one audience, checked with a `TokenReview`; the other backends follow (issue #2784). `zones-api` also requires mutual TLS: an Envoy sidecar (`zones-api/envoy.yaml`) takes only a client certificate that `spiffe-ca` signed with the URI SAN `spiffe://portableinfo.cloud/ns/cockpit-pages-system/sa/zones`, and Connect listens on the loopback. The Zones page reaches it through an Envoy sidecar (`zones/envoy.yaml`) that presents the SPIFFE certificate of the pod; Envoy watches the files and reloads when `csi-driver-spiffe` renews them. `csi-driver-spiffe` (`k8s/infra/csi-driver-spiffe-system/`) issues the SPIFFE identities: its CA `ClusterIssuer/spiffe-ca` is approved only by the driver's approver, so the cert-manager HelmRelease lists the signers its built-in approver may approve (`approveSignerNames`) and leaves `spiffe-ca` out; a new ClusterIssuer needs an entry there. The driver runs with `useOwnServiceAccount: true`, so the identity of each pod is built by the node driver, not vouched for by the API server. SPIRE (`k8s/infra/spire-system/`) runs next to it as a trial with its own trust domain `spire.portableinfo.cloud`: an agent on every node attests a pod by its ServiceAccount and hands it an X509-SVID over a socket that the SPIFFE CSI driver mounts. The server holds its datastore in memory and signs from a cert-manager CA (`spire-server-ca`); a workload gets an identity only from its own `ClusterSPIFFEID`, and the agent does not verify the kubelet certificate. The Run jobs call uses it: an Envoy sidecar (`jobs-api/envoy.yaml`) takes only the client identity `spiffe://spire.portableinfo.cloud/ns/cockpit-pages-system/sa/jobs` and Connect listens on the loopback; the page's sidecar (`jobs/envoy.yaml`) accepts only `spiffe://spire.portableinfo.cloud/ns/cockpit-system/sa/job-runner`. Both take the certificate and the trust bundle from the SPIRE agent over SDS (CSI volume `csi.spiffe.io`) and follow its rotation. The Run jobs page does not run under gVisor, because the SPIRE agent cannot attest a pod in it. `SPIFFE_PEER_SAN` in `k8s/clusters/homelab/cluster-vars.env` switches the SPIRE calls (Run jobs, fileserver admin page) to warn mode: every Envoy accepts any identity of the trust domain (set it to `spiffe://spire[.]portableinfo[.]cloud/.*`) and the two mTLS servers count the callers with a wrong one (`spiffe_shadow_denied`, alert `SpiffeIdentityMismatch`; a wrong server identity seen by a page is not counted); missing, each call accepts only its one identity. Reloader restarts the four Deployments when the value changes.
- Restarting a VM from the Update VMs page: the page (`agents-helpers-system`, zone `agents`) forwards the Restart button's call through an Envoy sidecar with its SPIRE identity to `vm-restart` (`vm-restart-system`, `core`, never exposed), whose Envoy accepts only that identity (`vm-restart-system/envoy.yaml`). `vm-restart` holds the passkey keys (`keys.pem`) and its ServiceAccount's one right, the `restart` subresource of the VMs named in `rbac.yaml`; it checks a fresh passkey signature over the VM on every restart, so the page, the Omni login and the sidecars cannot restart a VM without the person's authenticator. The call from `agents` to `core` is narrow in the way of the edge calls: authenticated, one port, one write.
- Ingress: `core` accepts connections from the cluster and the LAN (192.168.1.0/24) only, and `egress` from the cluster only (pods, the API server for webhooks, the nodes). The internet never connects inward to either zone. Cilium's `world` entity includes the internet, so a core policy names the LAN as `fromCIDR 192.168.1.0/24`, and an egress policy has no `world` and no CIDR. Kyverno `core-no-internet-ingress` and `egress-no-external-ingress` (warn and audit) check this the way the egress policy does; they turn to Deny when their lists are empty.
- No network policy uses the label yet.

### Namespace names

- A namespace is called `<component>-system` and holds one component or a closely tied set, for example `registry-system`, `github-tokens-system`.
- The zone is the label and never part of the name. A zone change is a reviewed commit that edits the label. The Kyverno zone policies check network policies at admission only, so after a change re-read the policies in that namespace. A name with the zone in it would be a second copy of the label that can drift.
- Name a namespace for what runs in it, not for who may reach the internet.
- A namespace that holds only the keys and generated credentials of one purpose says so (`github-tokens-system`), so the policies that read from it stay narrow.
- A pod that can delete or write shared state through a credential of its own has its namespace to itself (`registry-admin-system`), and the exposed page in front of it has another (`registry-admin-ui-system`).

## Pod security

### Pod Security Admission

Every namespace sets its level (`grep -r pod-security.kubernetes.io k8s`) except `kube-system` and `flux-system`, which get Talos's built-in default (enforce `baseline`, audit and warn `restricted`, `kube-system` exempt), set *outside the repo*. Not `restricted`:

- `baseline`: `arc-runners-system`, `policy-system`, `dependency-track-jobs-system`, `arc-controller-system`, `cdi-system`, `adguard-system`, `trivy-system`, `claude-vm-system`, `homeserver-vm-system`.
- `privileged`: `metallb-system`, `openebs-system`, `csi-driver-spiffe-system`, `registry-system`, `juicefs-system`, `kubevirt-system`, `kube-prometheus-stack-system`.

Pods created at runtime (CNPG, ARC, Kyverno, CDI, Trivy scan jobs) are not in the repo; their namespace's level applies.

### Container baseline

Workloads written here, and charts configured to match, set `runAsNonRoot`, `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`, `seccompProfile: RuntimeDefault`. CI fails below a 100 Polaris score; each deviation is an exemption with its reason in `k8s/infra/policy-system/polaris/helm-release.yaml`.
A read-only root filesystem does not cover volumes: check `volumeMounts` before ruling out a write (`claude-rc` mounts `/home/claude`, `/workspace`, `/tmp` writable).
Service account tokens are not mounted on most workloads written here (`automountServiceAccountToken: false`); other pods get the default token.

### Exceptions

Beyond the Polaris exemptions, Cilium is in `k8s/infra/cilium/rendered/`:

- Host network: Cilium agent, Envoy, operator; MetalLB speaker, node-exporter (also reads host `/`, `/proc`, `/sys`), Omni exposer, Talos static pods.
- Cilium agent: `NET_ADMIN`, `SYS_ADMIN`, `SYS_RESOURCE` and more, seccomp `Unconfined`, hostPath `/proc`, `/sys/fs/bpf`, `/sys/fs/cgroup`; privileged `mount-bpf-fs` init container.
- Privileged, root, hostPath `/dev`: OpenEBS LVM node plugin, KubeVirt `virt-handler` (also host PID).
- Root: Spegel (containerd socket, content store), CoreDNS, MetalLB speaker, Omni exposer. Privilege escalation allowed: Omni exposer, AdGuard Home.
- Writable root filesystem: `virt-operator`, `cdi-operator`, CDI pods, Omni exposer.

### CI runners (`arc-runners-system`, `baseline`)

Specs are in HelmRelease values (`k8s/apps/arc-runner/`), not `rendered/`. The namespace is zone `edge`: the runners execute code from outside. Two Kyverno exemptions follow from that (`edge-restricted-psa`: virt-launcher needs `baseline`; `edge-no-broad-rbac`: the ARC chart's manager Role reads Secrets that only exist at run time). No ServiceAccount here mounts a token (`automountServiceAccountToken: false`, the chart's by a post-renderer, `default` by `serviceaccount.yaml`).

- The scale sets `arc-github-runner-bootc-upload` and `arc-talos-gitops-light` have no privileged container; every privileged job runs in a runner VM (`k8s/virtualmachines/`, a guest of its own instead of root on a node).
- `bootc-e2e-runner-vm` serves public repositories, and `bootc-iso-runner-vm` serves `github-runner-bootc`.
- `bootc-private-runner-vm` serves the private repository `secretcustomer-platform-gitops`, a demo. Its jobs can read the runner App's key and the zot certificate of `build`, so that repository's committers are trusted like this one's.
- `arc-github-runner-bootc-upload` uploads to the fileserver (private only: a person makes a file public on the admin page) through an Envoy sidecar that presents the SPIRE identity of the pod (`fileserver/envoy.yaml`, port 8444); it holds no token. The VM `bootc-iso-runner-vm` holds a client certificate of the ClusterIssuer `fileserver-client` (one DNS name, port 8445); the other runners hold neither.
- Controls *outside the repo*: owner-only write access, approval for outside collaborators' runs, `environment: file-upload`.

### Virtual machines

- The VMs `claude-vm` and `homeserver-vm` (namespaces `claude-vm-system` and `homeserver-vm-system`) run in KubeVirt (masquerade; `claude-vm` forwards only port 22). Both namespaces opt in to the `ops` and `storage` elevate tiers.
- `claude-vm` holds the same GitHub App credential as the `claude-rc` pod, via cloud-init.
- The VMs poll `vm-upgrade` over plain HTTP. Each VM sends its own `X-Upgrade-Token`, written root-only by the VM's cloud-init `bootcmd` on every boot (from the VM's cloud-init Secret; a rotated token needs a restart). The listener rejects a token that does not match the VM in the path.
  On VM API paths the listener answers 401 unless the header matches the token of the VM in the path, so a VM acts only as itself. `/healthz` needs no token; sources the network policy rejects get no answer.
  Anything inside a VM can still make requests that get its token injected; a host in the path could answer `{"upgrade": true}`; the token is compared with `==` (`k8s/apps/agents-helpers/README.md`).

## Admission control

| Policy | Engine | On outage | Checks |
|---|---|---|---|
| `deny-world-egress` | Kyverno | Allows | Cilium policies may not allow `world` or `all`. Not applied in the VM namespaces. CIDR rules and Kubernetes NetworkPolicies not checked |
| `core-no-internet-egress` | Kyverno | Allows | Network policies in `core` namespaces may not allow FQDNs, `world`, `all` or a public CIDR. Warns only |
| `core-no-internet-ingress` | Kyverno | Allows | Network policies in `core` namespaces may not accept `world`, `all` or a CIDR outside the LAN, the pod range and the service range, or an ingress rule that names ports but no source. Warns only |
| `egress-no-external-ingress` | Kyverno | Allows | Network policies in `egress` namespaces may not accept `world`, `all`, any CIDR, or an ingress rule that names ports but no source. Warns only |
| `inject-trust-bundle` | Kyverno (mutating) | Allows | Mounts the trust-manager CA bundle into new pods, see below |
| `require-trust-bundle-reload` | Kyverno | Warns | A workload whose pod template has `public` or `java` must name its bundle for Reloader, see below |
| `require-namespace-psa-enforce` | Native VAP | Blocks | Every Namespace sets a PSA enforce level. Exempt: system namespaces, `flux-system` |
| `require-image-digest` | Native VAP | Blocks | Every container, init and ephemeral image has `@sha256:`. Exempt in `kube-system`: Talos and Omni generated pods |

Kyverno policies run at admission only; running pods are not re-evaluated. Files: `k8s/infra/{image-policies,policy-system,post/kyverno-policies}/`. The elevate page adds blocking VAPs that bound its grants (`k8s/apps/cockpit-system/elevate/`), and the jobs page one that bounds the Jobs it creates (`jobs/`).

### Trust bundle injection

trust-manager (`k8s/infra/cert-issuers/trust-bundles.yaml`) puts two ConfigMaps in every namespace, each with a PEM bundle (`ca-bundle.crt`) and a PKCS#12
truststore for Java (`ca-bundle.p12`, password `not-a-secret`, an integrity check on public data): `portableinfo-internal-ca-bundle` (`portableinfo-root-ca` only, the default) and
`portableinfo-ca-bundle` (public CAs plus the root CA).

The Kyverno `MutatingPolicy` `inject-trust-bundle` (`k8s/infra/post/kyverno-policies`) mounts one read-only into every container and init container
of a new Pod at `/etc/ssl/certs/ca-certificates.crt` and `/etc/pki/tls/certs/ca-bundle.crt`, and sets `SSL_CERT_FILE` and `NODE_EXTRA_CA_CERTS`.
Pods only, no autogen (a changed Deployment template would fight Flux drift detection). `failurePolicy: Ignore`: while Kyverno is down pods are
admitted unchanged.

| Annotation (or label of the same name) | Effect |
|---|---|
| `trust.portableinfo.cloud/inject: "false"` | Leave the pod unchanged |
| `trust.portableinfo.cloud/public: "true"` | Mount the public bundle instead of the internal-only one |
| `trust.portableinfo.cloud/java: "true"` | Also mount `ca-bundle.p12` at `/etc/trust-bundle/` and append `-Djavax.net.ssl.trustStore*` to `JAVA_TOOL_OPTIONS` |

- **Where to set:** the pod template (Helm `podAnnotations`), not the Deployment. Use labels where the owner cannot annotate: CDI importer pods (the `dataVolumeTemplates` carry the label; CDI copies all labels DataVolume to PVC to pod but only a
  fixed list of annotations, and an existing DataVolume is not updated).
- **Switch:** `TRUST_INJECT` in `k8s/clusters/homelab/cluster-vars.env` (default false; the homelab cluster sets `true`). A cluster built from empty leaves it off, with the
  `ZOT_MIRROR_*` variables, until trust-manager has synced the Bundles; pods created meanwhile pick the bundle up on restart.
- **Excluded:** `flux-system` (below), `cert-manager-system` (trust-manager's own pod would wait for a ConfigMap only trust-manager recreates) and
  KubeVirt `virt-launcher` pods (an annotation on a VM template would mark every running VM as needing a restart). `kube-system` is mutated.
- **Public CAs are opt-in.** There is no audit mode: a pod that calls a public site without `public: "true"` fails TLS after its next restart.
  Add it to every workload with `world` egress (`toFQDNs` or `world` in its network policy). Carrying it: ARC controller, runners and listeners,
  external-secrets, Traefik, Dependency-Track, gha-cache, AdGuard, fileserver-sync, `claude-rc`, agents-helpers-system
  urlshare, cockpit and vm-upgrade, CDI importers.
- **Restarts:** a subPath mount does not follow the ConfigMap and `reloader.stakater.com/auto` cannot see the injected volume, so put
  `configmap.reloader.stakater.com/reload: <bundle name>` on the workload or its pod template. Reloader skips bare pods and Jobs. The policy
  `require-trust-bundle-reload` warns when a Deployment, StatefulSet or DaemonSet with `public` or `java` on its pod template lacks the annotation
  or names the wrong bundle (workloads on the internal bundle are not checked). `claude-rc` carries `trust.portableinfo.cloud/reload: "false"` on
  the workload instead: a restart ends its session.
- **Alerts** (`k8s/infra/kube-prometheus-stack/prometheusrule-workloads.yaml`): generic rules cover the trust machinery. `AdmissionPolicyDenied`
  fires when any Kyverno policy in Deny mode rejects a request, and `AdmissionPolicyFailed` when one fails without rejecting (Warn, Audit, or a
  failed mutation such as a missing trust bundle injection or reload annotation). Both read counters that only move when a request is admitted or
  refused, so a standing problem shows within the Flux interval of 30 minutes. `ControllerReconcileFailing` covers trust-manager, `ReloaderReloadFailed` covers Reloader and
  `PodStuckContainerCreating` covers a missing ConfigMap. `TrustBundleConfigMapMissing` is the one trust-specific rule: a namespace lacks a bundle ConfigMap.
- **Runtimes:** Node trusts its built-in public CAs in addition. Java trusts exactly the mounted store (add `public: "true"` if it calls public
  sites; the JVM reads it once; the HTTP client must use JVM defaults); the Dependency-Track api-server is the only user. Go and Python images may
  ignore these paths (Python: `REQUESTS_CA_BUNDLE`).
- **ARC runners** use `public: "true"` and no longer mount the CA at `/usr/local/share/ca-certificates` or set `RUNNER_UPDATE_CA_CERTS`
  (`run.sh` would run `update-ca-certificates` on the mounted file and fail). `images/github-actions-runner` needs no change. Not covered: a
  JDK's own `cacerts` and the `/etc/ssl/certs/*.pem` hash links.
- **Flux is the exception.** `flux-system` is excluded and the FluxInstance patch (`k8s/clusters/homelab/flux-instance.yaml`) mounts
  `portableinfo-ca-bundle` into source-controller as an optional directory volume read through `SSL_CERT_DIR`. trust-manager is installed from an
  OCIRepository that source-controller fetches through zot, so waiting for the ConfigMap would deadlock a recovery in which it is gone; the switch
  does not help there.

## Identity and RBAC

- Flux is cluster-admin. Roles that can `pods/exec` (named in the Polaris exemptions): the Flux cluster-admin bindings, `flux-web-admin`, `flux-web-user` (wildcard read), the `cloudnative-pg` and `kubevirt-operator` operators, the `claude-debug` tier.
- `claude-rc` ServiceAccount `claude`: built-in `view` (no Secrets) plus read of nodes, PVs, StorageClasses, CRDs, ClusterRoles and bindings. No write verbs, no `pods/exec` (`k8s/apps/claude-system/rbac.yaml`).
- The `claude-rc` pod also holds: the claude.ai login on a PVC; a one-hour GitHub App installation token (Contents, Pull requests, Workflows read/write on installed repositories); an Omni service account with role Reader (TTL 365 days); the Dependency-Track key of the `claude-triage` team (analysis read/create/update; no BOM upload, no admin); optionally a `read:packages` GHCR token and a read-only Cloudflare API token.
- Elevate tiers (`ops`, `debug`, `storage`, `flux`; `k8s/apps/cockpit-system/clusterrole-elevated.yaml`) are bound per opted-in namespace (`claude-elevate/<tier>` label) by the granter (`claude-elevator`) for a short-lived token, only for a request signed with an enrolled passkey (`elevate/keys.pem`). No tier patches workloads except `debug` on `pods/ephemeralcontainers`. `debug` (`pods/exec`, `attach`, `portforward`) is opted in by `adguard-system` and `shelly-mqtt` only.
- `claude-elevator` (the granter pod, no ingress for requests) can create ServiceAccounts, RoleBindings and tokens cluster-wide; `claude-elevate-api` (behind the Elevate page) cannot; the VAPs pin `bind`, `patch`, `delete` and `token` to the tier names. `job-runner` (the jobs page) can create Jobs cluster-wide, only in namespaces labelled `jobs/run` (VAP `job-runner`).

## Secrets

- Committed secrets are SOPS/age encrypted (`.sops.yaml`), checked in CI. Flux decrypts with `flux-system/sops-age`; the age key is outside Git.
- Generated secrets never enter Git (Dependency-Track KEK and admin password, fileserver upload token, per-VM poll tokens, Garage keys). They come from External Secrets in `secret-store-system`. Each consuming namespace has its own read-only ClusterSecretStore (`secret-store-<namespace>`, usable only from that namespace), backed by a ServiceAccount whose Role can `get` only the named Secrets it needs; the writer store `secret-store` is usable only from `secret-store-system` itself, for the PushSecrets.
- Losing the Dependency-Track KEK makes its encrypted content unreadable.
- Certificates: internal CA (`portableinfo-root-ca`) for zot, Hubble and the runners' trust bundle; Let's Encrypt DNS-01 through Cloudflare for AdGuard. harper-pad's database uses client certificates.

## Supply chain

- Renovate pins digests and automerges patch and digest updates, except components listed in `.github/renovate.json5`.
- Pull path: containerd, Spegel, zot, upstream (`docs/registry-mirrors.md`). Container images pin digests, so the mirror cannot change what runs. Pulled by tag instead: the VM disks (`*-containerdisk:latest`, imported by CDI).
- Every mirror copy is signed by the mirror-signer in the cluster, which holds the images key: the mirror workflows hold no signing key. The signer signs a digest only if zot holds the digest that upstream serves for the listed tag and, where `.github/mirror/mirror-verify.yaml` has a rule, the upstream signature verified; the signature records the source, and the copy carries provenance (`docs/registry-mirrors.md`).
- zot verifies the signature of every mirror copy against `cosign/images.pub` and vmalert alerts on copies that fail (`k8s/infra/registry-system/zot/README.md`, "Signatures"). That is a report: nothing blocks a pull of an unsigned copy.
- Images built here carry no signature. They are in the mirror lists, so the mirror-signer signs their zot copies, and they are scanned with Trivy (`.github/workflows/`).
- Third-party images listed in `images/patched/copa.yaml` are patched with Copacetic and published under `ghcr.io/casperthygesen/talos-gitops/patched/`, signed like our own images (`docs/releasing.md`).

### Node-level image verification

Nodes pull only from zot (`skipFallback` in `patches/shared/zot-mirrors.yaml`), and `patches/shared/image-verification.yaml` makes Talos verify the cosign signature of every pulled image against `cosign/images.pub` before it uses it. One rule per mirrored registry; an image from another registry is pulled unverified.

- The signature checked is the mirror-signer's: it signs a copy only if zot holds the digest that upstream serves, after the upstream signature check (`docs/registry-mirrors.md`). A copy exists in zot after the digest pin and the scan passed.
- Keep the key in the patch in step with `cosign/images.pub`.
- Apply as an Omni patch on one machine first and check that its pulls and pods still start, then cluster-wide. Remove the patch to go back. A failing rule rejects the pull.
- Read in the Talos 1.14.7 source (`internal/pkg/containers/image/verify`, `pull.go`): the `certificate` field is parsed as a PEM public key, so the bare `cosign/images.pub` ECDSA key works and a certificate would not; a rule's `*` matches across `/`; the signature is fetched through the same registry configuration as the pull (zot, no fallback with `skipFallback`) from the OCI referrers, the bundle tag or the legacy `sha256-<digest>.sig` tag, the last of which the mirror workflows write; a public key rule checks neither the transparency log nor a timestamp, so it works offline; the policy covers pulls of the kubelet for pods as well as Talos's own.
- Not tested on a node: the whole chain. After applying to one machine, `talosctl image ls` shows `talos.dev/verified` on the images that were pulled after the patch; an image already in the node's store is not checked again.

### Vulnerability data flow

```mermaid
flowchart TB
  trivy["Trivy scan jobs: offline, databases from zot"] -->|"SbomReport only"| hook[sbom-hook]
  hook --> dt["Dependency-Track: project per image, version = digest (tag if none)"]
  dt -->|"Trivy analyzer query"| ts[trivy-service]
  dt -->|"not affected, false positive, resolved"| vex["daily vex-export Job"]
  vex -->|"PR to vex/, review required"| repo["vex/ on main, plus hand-written statements"]
  hub["Trivy VEX Hub"] --> cache["vex-cache image"]
  repo --> cache
  cache -->|"hides findings after the next report regeneration"| trivy
```

- Trivy scans running workloads with `scanners: [vuln]` (exposed-secret scanning off). `arc-runners-system` and `arc-controller-system` are excluded. No scan of the Talos OS or VM guests.
- Trivy ignores `not_affected` and, below HIGH, `will_not_fix`. Its Rego policy (`k8s/infra/trivy-system/trivy-operator/ignore/ignore-policy.rego`) also drops minor findings that the cluster setup mitigates, and `trivyignore.yaml` lists accepted CVEs. HIGH and CRITICAL stay visible except where listed. Scan jobs are offline and reach only the Trivy server and zot.
- A hidden finding need not come from a Dependency-Track decision (VEX Hub, hand-written statements). Only `Dependency-Track`-authored documents are exported, via a GitHub App PR that `main` review gates. Trivy matches statements by PURL and digest, so a decision on a tag-versioned project is not exported (`vex/README.md`).

## Using this for a CVE

| If the vulnerability needs | Fact |
|---|---|
| Network access from the internet | Only the five *Internet* entries; the rest has default-deny ingress |
| Network access from the LAN | The LAN table plus host-network listeners (node-exporter 9100); others accept pod and node traffic as listed |
| A connection out to an attacker host | FQDN allowlist, except the VMs, `urlshare`, `harper-pad-admin`; broad list for runners (*Network*) |
| A writable root filesystem, root, capabilities, privileged container, node access | Only the *Exceptions* and the runners; volumes can still be writable (*Container baseline*) |
| A service account token | Not mounted on listed pods; otherwise check the pod's ServiceAccount |
| Reading Secrets across namespaces | `claude` cannot read Secrets; the `secret-store*` stores read only their own namespace, and each reader only the Secrets named in its Role; `renovate-operator` reads Secrets by name only in `renovate-system` (Role, `rbac.ownNamespaceOnly`) |
| A shell in a pod | `pods/exec` holders in *Identity and RBAC* |
| A changed image or tag | Digest required by a native VAP; our own images also need a cosign signature (*Admission control*) |
