# agents-helpers-system

Helpers of the agent that reach the internet: the Update VMs page, the share URLs page and the cockpit. Each is a Redpanda Connect pod with a page behind the Omni login. The namespace has zone `agents`; `claude-rc` and the VMs call them, and they read the pages in `claude-system`.

Their network policy is `networkpolicy.yaml`, their secrets come from the `secret-store-agents-helpers-system` store.

## Update VMs buttons

`vm-upgrade/` holds a Redpanda Connect with one in-memory flag per VM (`claude-vm`, `homeserver`, `bootc-mirror-runner`, `bootc-build-runner`, `bootc-e2e-runner`, `bootc-iso-runner`, `bootc-homeserver-runner`, `bootc-private-runner`) and two listeners. Each VM polls its flag and
runs `bootc upgrade --apply` itself (units in [homeserver-bootc](https://github.com/casperthygesen/homeserver-bootc)); the cluster never connects to
a VM and never sends it a command. The Restart button is a different thing: the page forwards it, with the passkey signature, to `vm-restart` (`k8s/apps/vm-restart-system/`), which restarts the VM through the Kubernetes API; the page holds no right for it. The page also shows the digest of each VM's latest image in `ghcr.io` (cached 5 minutes, read with the `ghcr-pull`
read:packages token like the cockpit page, egress to `ghcr.io` only) and marks a VM "Update available" when it runs an older one; without the Secret
the Latest row says "unknown".

```mermaid
sequenceDiagram
    autonumber
    actor You as You (browser)
    participant Omni as Omni exposer (Omni login)
    participant UI as Connect :8080 ui
    participant Flag as In-memory flags (per VM: pending, last_poll, status)
    participant Poll as Connect :8081 poll (MetalLB 192.168.1.244)
    participant Timer as VM timer (every 60 s, root), one per VM
    participant Bootc as bootc-fetch-apply-updates.service

    You->>Omni: open Update VMs
    Omni->>UI: GET /
    UI-->>You: one row per VM
    You->>UI: POST /api/v1/vms/VM/upgrade (X-Requested-With header)
    UI->>Flag: set VM:pending = now (expires after 10 min)
    UI-->>You: queued

    loop every 60 s, per VM
        Timer->>Poll: POST /api/v1/vms/VM/report: booted and staged deployment (with the VM's X-Upgrade-Token)
        Poll->>Flag: store VM status, set VM:last_poll = now
        Timer->>Timer: last upgrade under 1 h ago? then skip the claim
        Timer->>Poll: POST /api/v1/vms/VM/claim
        Poll->>Flag: read VM:pending, then clear it
        Poll-->>Timer: upgrade: true or false
    end

    Note over Timer,Bootc: only when upgrade is true
    Timer->>Bootc: systemctl start --no-block
    Bootc->>Bootc: bootc upgrade --apply (reboots only if a new image exists)

    You->>UI: GET /api/v1/status (every 5 s)
    UI-->>You: per VM: queued? last poll, running and staged version
```

| Listener | Reached through | Endpoints |
|---|---|---|
| `:8080` page | Omni service exposer, `Service/vm-upgrade` (port 50092, behind Omni login) | `GET /` the page, `GET /api/v1/status`, `POST /api/v1/vms/<vm>/upgrade` (needs the header `X-Requested-With: vm-upgrade-button`, so a form on another site cannot post it) |
| `:8081` poll | MetalLB `vm-upgrade-lb`, 192.168.1.244, plain HTTP; every request needs the `X-Upgrade-Token` of the VM in the path | `POST /api/v1/vms/<vm>/report`: the VM's booted and staged ostree deployment (also counts as a poll); `POST /api/v1/vms/<vm>/claim`: answers `{"upgrade": true}` once per click, then clears the flag |

`<vm>` is `claude-vm`, `homeserver`, `bootc-mirror-runner`, `bootc-build-runner` `bootc-e2e-runner`, `bootc-iso-runner`, `bootc-homeserver-runner` or `bootc-private-runner` (the list is `vm_names` in `redpanda-connect.yaml`); anything else is a 404. `bootc-private-runner` has no token and no poller, so the page can only restart it. A further VM needs its name there, two more lines in
the `/api/v1/status` handler, its pod selector in `CiliumNetworkPolicy/vm-upgrade` (ingress and egress), a label in `index.html`, a token (a `Password`
generator and `PushSecret` in `k8s/infra/secret-store/`, an entry in `vm-upgrade/externalsecret.yaml` plus a way into the guest (below), an env var in `deployment.yaml`), and the `dnsConfig` in the VM's `virtualmachine.yaml`.

The page groups the VMs by the annotations of the `VirtualMachine` objects: `vm-upgrade.portableinfo.cloud/name` (the name above) and `vm-upgrade.portableinfo.cloud/group`. The pipeline lists the VMs through the Kubernetes API (ServiceAccount `vm-upgrade`, `list` on `virtualmachines`) and returns `groups` in the status; the cockpit panel uses the same answer. A VM without them is listed last under "Other VMs"; a further VM needs both annotations.

The flag lives 10 minutes and is cleared by the first claim, so one click is at most one upgrade; a pod restart drops an unclaimed click.
The poll listener has no way to queue an upgrade, and the page listener has no `claim`.

### Access and DNS

Each VM has its own token (`claude-vm-upgrade-token`, `homeserver-vm-upgrade-token`, `bootc-mirror-runner-vm-upgrade-token`, `bootc-build-runner-vm-upgrade-token`, `bootc-e2e-runner-vm-upgrade-token`, `bootc-iso-runner-vm-upgrade-token`, `bootc-homeserver-runner-vm-upgrade-token`), generated in `secret-store-system`,
and the poll scripts send the file `/run/vmupgrade/token` as `X-Upgrade-Token`. Each VM's cloud-init Secret (an ExternalSecret in its namespace) carries the token
and a `bootcmd` writes the file, root-only, on every boot, so a rotated token needs a restart of the VM.
The listener answers 401 unless the header equals the token of the VM in the path (and 401 for every VM when its token is unset), so a VM can only claim and report
for itself, and a LAN host, a node's host-network process or a pod that is not a VM has no token. The `/healthz` path is open. Cilium does not inject the header:
an L7 rule on a LoadBalancer address backed by a pod sends the pod's replies around Envoy, and the VM resets them.

Ingress lets in the two VM pods and, for traffic source-NATed to the node the VM runs on, `host` and `remote-node` (`CiliumNetworkPolicy/vm-upgrade`);
the token, not the source address, is the authentication. Limits: the poll is plain HTTP, so a host in the path could answer `{"upgrade": true}` (bounded by each
VM's one-upgrade-per-hour limit); the token is readable by root in its VM; it is compared with `==`, not in constant time. Rotating a token: delete the key in the
`secret-store-system` namespace Secret; External Secrets regenerates it, Reloader restarts the listener, and the VM's file follows within kubelet's sync delay (about a
minute) with no VM restart. Polls fail with 401 until both sides have the new value.

The VMs resolve `vm-upgrade.portableinfo.cloud` through the router (`dnsConfig` in `virtualmachine.yaml`), and claude-vm and homeserver poll `http://vm-upgrade.portableinfo.cloud`
(`PAGE_URL` in their `vm-upgrade-poll.conf`). The one manual step is the Cloudflare record (DNS only, like `otel.portableinfo.cloud`): an `A` record `vm-upgrade` -> `192.168.1.244`. Until it exists the
VMs log that the page is unreachable and try again a minute later. Changing the name means editing those two files and restarting the VMs.

Check from a VM: `curl -s -XPOST http://vm-upgrade.portableinfo.cloud/api/v1/vms/claude-vm/claim` answers `{"upgrade":false}` while nothing is queued. From any
other address it answers 401. To confirm the injection, request the claim path of the other VM from a VM: 401.

The page shows, per VM, when it last polled and what it runs (booted version and image digest, and the staged version if any), so a dead timer is
visible and you can tell whether an update is waiting for a reboot.

The report is deliberately dumb: the VM reads `rpm-ostree status --json` (local ostree data, no registry call) and sends three strings. Connect keeps
only those fields, with plain characters and at most 64 of them, and the page shows them as text. It does not say whether a newer image exists: that
needs a registry request, which the VM does not make for the page. A spoofed report could only change what the page displays.

## Share URLs (approval-gated page fetch)

`urlshare/` lets Claude read an article without a wider egress allowlist. Claude asks, the owner approves the exact URL, the pod fetches it once.

```mermaid
flowchart LR
    CL["claude-rc<br/>or a LAN host"] -->|"GET /?url=… via MetalLB 192.168.1.245"| API
    API -->|"202 pending, 200 page, 403, 502, 410"| CL
    YOU["You<br/>Omni login"] -->|"approve or reject the exact URL"| UI
    subgraph POD["Pod urlshare (Redpanda Connect)"]
        API[":8081 api<br/>only records a request"]
        UI[":8080 page"]
        MEM[("bucket urlshare (garage-system), 24 h TTL<br/>index + body per id")]
        FETCH["fetch once<br/>10 s, html or text, 2 MiB"]
    end
    API -->|"new URL: pending, not fetched"| MEM
    MEM -->|"approved: stored page"| API
    UI -->|"list, set status"| MEM
    UI -->|"approve"| FETCH
    FETCH -->|"store page"| MEM
    FETCH -->|"Cilium egress: public IPs, TCP 80 and 443"| NET["public sites"]
    FETCH -.->|"private, loopback, link-local: dropped"| BLOCK["10/8, 172.16/12, 192.168/16, 127/8, 169.254/16"]
```

A request is `pending` until you decide, then `approved`, `failed` (approve again to retry) or `rejected`. Every state is forgotten after 24 h, or at once with the page's **Clear cache** button (a card that shows how many pages and KiB are stored; the button asks a second time on the page, no browser dialog, and goes back after 8 seconds if you do nothing).

| Listener | Reached through | Endpoints |
|---|---|---|
| `:8081` api | MetalLB `urlshare-lb`, 192.168.1.245, plain HTTP, only from `claude-rc` and 192.168.1.0/24 | `GET /?url=<URL-encoded URL>` (or `/<id>`): `200` the stored page, `202` pending (nothing fetched), `403` rejected, `502` fetch failed (`error` says why), `410` expired, `400` not an acceptable URL, `429` too many waiting |
| `:8080` page | Omni service exposer, `Service/urlshare` (port 50096, behind Omni login) | `GET /` the page, `GET /api/v1/requests`, `POST /api/v1/requests/<id>/approve\|reject`, `POST /api/v1/cache/clear` (deletes every stored page and the request list; both POSTs need `X-Requested-With: urlshare-approval`) |

- **Flow:** an unknown URL becomes `pending` and is not fetched. Approving fetches it (10 s timeout, redirects followed) and stores the HTML, plain
  text or JSON. Requests, decisions and pages live 24 h in the `urlshare` bucket of the shared Garage (three nodes, so not tied to one node; at most 100 requests), so they survive a restart and a reschedule.
  The file cache has no expiry of its own: the app deletes the page of each expired request, and a page whose request is no longer in the list
  (a crash between the two writes) is not cleaned up. Use Clear cache, or empty the bucket, to wipe everything.
- **Where it can fetch from** is decided by `CiliumNetworkPolicy/urlshare`, not by the app (Redpanda Connect cannot inspect the address it
  connects to): TCP 80 and 443 to addresses outside the private, loopback, link-local and other special ranges, so a name that resolves to
  one, or a redirect to one, is dropped and the fetch fails. The app also refuses non-http(s) URLs, other ports, user names, IP literals and
  names such as `*.local`, and keeps only `text/html`, `application/xhtml+xml`, `text/plain` and `application/json`. Nothing is executed; pages are served with
  `Content-Security-Policy: sandbox` and `nosniff`.
- **Limits that are weaker than they look:** the 2 MiB size limit is checked after the download (Connect has no download limit), so a larger
  page is only bounded by the 10 s timeout and the 384Mi memory limit, and a fetch holds up other requests until it ends (one pipeline
  thread, so the list of requests is never written twice at once). The approval page has no login of its own: it is the Omni exposer's.
- **Manual step:** a Cloudflare `A` record `urlshare` -> `192.168.1.245` (DNS only, like `vm-upgrade`). Inside the cluster
  `http://urlshare-lb.agents-helpers-system.svc/` works without it.

## Links in the pages

The pages hold no hostnames or GitHub owner. `index.html` has `@@OMNI_URL@@`, `@@COCKPIT_URL@@`, `@@GITHUB_URL@@` and `@@GITHUB_ORG@@` placeholders that the pod fills from its environment when it serves the file; the Redpanda Connect configs read `GITHUB_ORG` the same way. The values come from the `page-links` ConfigMap (`configMapGenerator` in `kustomization.yaml`).

## Cockpit

Status page for the cluster, GitHub and the homelab (issue #849), behind the Omni login (`Service/cockpit`, port 50097). A Redpanda Connect pod:
`GET /api/v1/status` reads every source in parallel, one branch each, so a source that is down only leaves its own panel out. It sends only GETs and keeps
no state.

Redpanda Connect is reused rather than a new runtime: the other pages here already run it, it queries VMSingle (`usage/`) and calls the Kubernetes API (`elevate/`), and a status page is a few HTTP reads with a small mapping each. Nothing extra to build, scan or keep pinned.

```mermaid
flowchart LR
  you([Browser]) -->|HTTPS, Omni login| omni[Omni exposer]
  omni -->|GET only| cockpit["cockpit<br/>Redpanda Connect<br/>index.html, /api/v1/status"]

  cockpit -->|"drops, alerts, disk, Trivy"| prom[(VMSingle :8428)]
  cockpit -->|"GET /results.json"| polaris[polaris-dashboard :8080]
  cockpit -->|"Flux, Renovate projects"| api[kube-apiserver]
  cockpit -->|"search: pulls, issues"| gh[api.github.com :443]

  app[GitHub App] -->|"JWT, 1 h token"| es[ExternalSecret<br/>every 30 min]
  es -->|"mounted file"| cockpit

  cockpit -->|"GET /api/v1/requests"| urlshare[urlshare :8080]
  cockpit -->|"GET /api/v1/status"| vmup[vm-upgrade]
  cockpit -->|"latest image digest"| ghcr[ghcr.io :443]
  poller["claude-rc usage-poller :4195"] -->|"scraped (PodMonitor claude-rc)<br/>5 h and 7 d usage"| prom

  classDef new fill:#e4eefb,stroke:#2a78d6,stroke-width:2px,color:#0b0b0b
  class cockpit new
```

| Panel | Source |
|---|---|
| Dropped traffic, firing alerts, disk | VMSingle and vmalert (`cilium:hubble_drop_policy_denied:total`, a recording rule over `hubble_drop_total` in `prometheusrule-cilium.yaml`; `/api/v1/alerts` from vmalert, `node_filesystem_*`). The Omni key, certificate and ExternalSecret alerts show under alerts |
| Flux | Kubernetes API (`cockpit` ClusterRole: get and list on Kustomizations and HelmReleases) |
| Renovate runs | VMSingle, series of the isolated cluster (`cluster="homelab-runners"`): kube-state-metrics' `renovate_project_*` and `renovate_job_info`, the operator's `last_execution_duration_seconds` and `renovatejob_suspended` |
| Polaris score | `polaris-dashboard` `/results.json` |
| Trivy vulnerabilities | VMSingle, from the trivy-operator metrics (`trivy_image_vulnerabilities` for the counts per severity and the worst images, ranked most critical then high like the Trivy page, `trivy_vulnerability_id` for the critical findings with CVSS score and fixed version). The operator exports one series per container, so the queries take the `max` per `image_digest` first and an image run by several pods is counted once. Findings are per package, so one CVE in three packages counts three times. Critical is red, high amber, the rest only counted |
| Pull requests, issues | GitHub search over all repositories of the owner the App is installed on (private ones included), with the cockpit's own one-hour read-only App token (generated in `github-tokens-system`, copied by `cockpit/externalsecret.yaml`) |
| Running versions | `vm-upgrade` `GET /api/v1/status`, compared with the digest of each VM's `latest` image in `ghcr.io`, read with the runner's `ghcr-pull` read:packages token (`homeserver-bootc` is a private package) |
| Share URLs | `urlshare` `GET /api/v1/requests` on the approval listener (read-only, never the page content): what waits for approval and what was decided in the last 24 hours. `CiliumNetworkPolicy/urlshare` lets the cockpit pod in on `:8080` |
| Elevate Claude | `claude-elevate` `GET /api/v1/status` on the page listener: the active grants (tier, namespace, expiry), nothing else; the status's csrf value is dropped in the mapping. `CiliumNetworkPolicy/claude-elevate` lets the cockpit pod in on `:8080` |
| Scheduled jobs | `jobs` `GET /api/v1/status` on the page listener: namespace, name, schedule, time zone, suspended, last run; the csrf value is dropped in the mapping. The next run is computed in the page. `CiliumNetworkPolicy/jobs` lets the cockpit pod in on `:8080` |
| Claude usage | VMSingle, from the `claude_plan_*` metrics the `usage-poller` container of `claude-rc` exports (see "Claude usage from the pod"): the last value of 24 hours, and `claude_plan_usage_polled_timestamp_seconds` for how old it is |

### Links through Omni and on the LAN

The pages run in two places: through Omni (`OMNI_URL`, every page) and on the LAN (the Raspberry Pi kiosk, `images/rpi-bootc`). A page tells them apart by its own host name. Links stay in the same tab, and every page that has a back link goes to the cockpit of the place it is in.

On the LAN each read-only page has its own MetalLB address, a `<name>-lb` Service next to its `service.yaml` with `externalTrafficPolicy: Local`, and its network policy admits `192.168.1.6-200` (the DHCP range and the kiosk, `192.168.1.200`); the pages are read-only and have no login. `Local` is what keeps the client address for that rule; one shared address would need `Cluster`, which hides it. The addresses are in `LAN_HOSTS` of the cockpit page, in `COCKPIT_HOME` of the other pages and in `GARAGE_PAGES` of the Volumes page; they have to match the Services:

| Page | Address |
|---|---|
| Cockpit | `192.168.1.242` |
| Volumes | `192.168.1.221` |
| Claude usage | `192.168.1.222` |
| Registry | `192.168.1.223` |
| Trivy | `192.168.1.224` |
| Zones | `192.168.1.225` |
| Garage (JuiceFS, shared) | `192.168.1.226`, `192.168.1.227` |

The links that need Omni are left out on the LAN: Update VMs, Share URLs, Elevate Claude and Run jobs (they change things, and Omni's login is their only protection), Hubble, Flux, zot and Renovate (no way back, or another cluster), Polaris (its report lists the cluster's weak spots), and GitHub, Dependency-Track and the CVE pages (the kiosk is not logged in). The kiosk address is the first line of `/etc/kiosk/url`.

### On the iPhone Home Screen (cockpit and share URLs pages)

The page is made for Safari's "Add to Home Screen": it opens full screen (`apple-mobile-web-app-capable`), has an inline 180 px touch icon, keeps clear of
the notch and home indicator (`viewport-fit=cover` and `env(safe-area-inset-*)`), uses 44 px touch targets and no hover-only styles, and refreshes on resume
and on a pull down from the top (there is no reload button in a Home Screen app). There is no manifest and no service worker: the page is behind the Omni
login, and neither request would carry its cookies, so the icon is a data URI and the page needs the network. After changing the icon, remove the Home Screen
entry and add it again; iOS caches it.
