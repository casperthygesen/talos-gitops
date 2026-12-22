# Internet access

Overview of which workloads reach the internet and why, and how traffic gets in. Namespaces start from default deny; the rules are Cilium policies (`CiliumNetworkPolicy`, in `networkpolicy.yaml` or `ciliumnetworkpolicy.yaml`) next to each workload. Detail and controls: `docs/security.md`.

## Outbound

### Any destination

| Workload | Why |
|---|---|
| `claude-vm` | No pod-level allowlist; a gateway inside the VM (nftables by UID, dnsmasq, iron-proxy) limits the agent users to a host list |
| `homeserver-vm` | No pod-level allowlist and no gateway |
| CDI importer pods (`claude-vm`, `homeserver-vm`) | Download disk images |

### Any public address, fixed ports

| Workload | Ports | Why |
|---|---|---|
| `urlshare` | 80, 443 | Fetches pages the owner shares. Private, loopback, link-local and CGNAT ranges are excluded |
| `harper-pad-admin` | 7844, 443 | Cloudflare tunnel and API |

### Named hosts only

| Workload | Destinations | Why |
|---|---|---|
| `arc-controller-system`, `arc-runners-system` | GitHub, registries, OS package mirrors | Runner control plane and CI jobs |
| Renovate, in the isolated cluster's VM `talos-runner-vm` (`arc-runners-system`) | GitHub, registries, package indexes, chart repositories | Dependency updates |
| `dependency-track-system` | Vulnerability feeds, package registries | Vulnerability and component data |
| `dependency-track-jobs-system` | `github.com`, `api.github.com` | The VEX export opens a pull request |
| `cert-manager` | Let's Encrypt, Cloudflare API, public resolvers | ACME DNS-01 |
| `external-secrets` | `api.github.com` | GitHub access token generator |
| `gha-cache` | GitHub Actions hosts | Actions cache protocol |
| `fileserver-sync-system` | `*.r2.cloudflarestorage.com` | R2 object storage |
| `electricity-price-system` | `api.energidataservice.dk` | Spot prices and tariffs |
| `traefik` | Cloudflare tunnel, `api.cloudflare.com`, `1.1.1.1` | Tunnel to Cloudflare |
| `adguard-home` | DoH upstreams, blocklists | DNS upstreams and filter lists |
| CoreDNS | LAN, public resolvers | Upstream DNS |
| `claude-rc` | Anthropic, GitHub, documentation hosts | Agent and its references |
| `cockpit` | `api.github.com`, `ghcr.io` | Repository and image lookups |
| `vm-upgrade` | `ghcr.io` | Image lookups |

Everything else has no route to the internet.

## Inbound

- **Internet:** only through Cloudflare tunnels. `cloudflared` runs outbound in `ingress-tunnel-system` and forwards to Traefik in `ingress-system`, and `harper-pad-admin` (namespace `harper-pad-admin-system`, zone `edge`) has its own sidecar. There is no inbound port from the internet in the cluster; any router port forward is outside the repo.
- **LAN:** MetalLB `LoadBalancer` addresses in `192.168.1.221-254` for zot, VMSingle, AdGuard DNS, Mosquitto, Garage S3, the Renovate job cache, gha-cache, `urlshare`, `vm-upgrade` and VM SSH. Each policy admits only its own LAN or IoT range, or `world` where the service is its own authority.
- **Node host network:** the Omni service exposer publishes annotated services. Access is Omni's login.

Per-address policy and authentication: `docs/security.md`, *Reachability*.
