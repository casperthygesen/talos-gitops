# Internet access

Overview of which workloads reach the internet and why, and how traffic gets in. Namespaces start from default deny; the rules are the `networkpolicy.yaml` next to each workload. Detail and controls: `docs/security.md`.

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
| `claude-urlshare` | 80, 443 | Fetches pages the owner shares. Private, loopback, link-local and CGNAT ranges are excluded |
| `harper-pad-admin` | 7844, 443 | Cloudflare tunnel and API |

### Named hosts only

| Workload | Destinations | Why |
|---|---|---|
| Flux controllers | GitHub, `ghcr.io`, quay | Sources and OCI artifacts |
| `arc-controller-system`, `arc-runners-system` | GitHub, registries, OS package mirrors | Runner control plane and CI jobs |
| `renovate-system` | GitHub, registries | Dependency updates |
| `zot` | Docker Hub, GHCR, quay, gcr, `registry.k8s.io` | Pull-through registry mirror |
| `dependency-track-system` | Vulnerability feeds, package registries | Vulnerability and component data |
| `cert-manager` | Let's Encrypt, Cloudflare API, public resolvers | ACME DNS-01 |
| `external-secrets` | `api.github.com` | GitHub access token generator |
| `kyverno` | `ghcr.io`, Sigstore | Image signature verification |
| `gha-cache` | GitHub Actions hosts | Actions cache protocol |
| `fileserver` | `*.r2.cloudflarestorage.com` | R2 object storage |
| `traefik` | Cloudflare tunnel, `api.cloudflare.com`, `1.1.1.1` | Tunnel to Cloudflare |
| `adguard-home` | DoH upstreams, blocklists | DNS upstreams and filter lists |
| CoreDNS | LAN, public resolvers | Upstream DNS |
| `claude-rc` | Anthropic, GitHub, documentation hosts | Agent and its references |
| `claude-cockpit` | `api.github.com`, `ghcr.io` | Repository and image lookups |
| `claude-vm-upgrade` | `ghcr.io` | Image lookups |

Everything else has no route to the internet.

## Inbound

- **Internet:** only through Cloudflare tunnels. `cloudflared` runs as an outbound sidecar in the Traefik pod, and `harper-pad-admin` has its own. There is no inbound port from the internet in the cluster; any router port forward is outside the repo.
- **LAN:** MetalLB `LoadBalancer` addresses in `192.168.1.221-254` for zot, Dependency-Track API, Prometheus, AdGuard DNS, Mosquitto, `claude-urlshare`, `claude-vm-upgrade` and VM SSH. Each policy admits only its own LAN or IoT range, or `world` where the service is its own authority.
- **Node host network:** the Omni service exposer publishes annotated services. Access is Omni's login.

Per-address policy and authentication: `docs/security.md`, *Reachability*.
