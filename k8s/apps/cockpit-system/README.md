# cockpit-system

The status and break-glass pages the cockpit links to: usage, Trivy, Volumes, Garage (one per cluster), Registry, Elevate, Run jobs and Zones. `elevate-api`, `jobs-api`, `registry-config` and `zones-api` run here; the other pages run in `cockpit-pages-system`. Each is a Redpanda Connect pod with a page behind the Omni login. The namespace has zone `core` and no internet access. The cockpit pod itself runs in `agents-helpers-system` because it calls GitHub.

The Usage, Trivy, Volumes, Garage, Registry and Zones pages only read and run in `cockpit-pages-system` (zone `edge`, `../cockpit-pages-system/`): the sections below describe them, and the paths `usage/`, `trivy/`, `volumes/`, `garage/`, `registry/` and `zones/` are in that directory. `registry-config/` and `zones-api/` stay here: they hold the ServiceAccount tokens that read the retention rules of zot's ConfigMap and the cluster, and serve only that to their page. Each accepts a call only with a ServiceAccount token that the kubelet projects into the page pod for the audience `zones-api` or `registry-config`, checked with a `TokenReview` (`ClusterRole` rule `tokenreviews: create`) and bound to the page's ServiceAccount (`zones`, `registry` in `cockpit-pages-system`, no rights). `zones-api` also takes only mutual TLS on port 8443: an Envoy sidecar (`zones-api/envoy.yaml`, serving certificate `zones-api-tls` from the internal root CA) accepts a client certificate signed by `spiffe-ca` (the Bundle `spiffe-ca-bundle`) whose URI SAN is the Zones page's SPIFFE identity, and Connect listens on the loopback. Both Envoy proxies (this one and the Zones page's) serve only `/stats/prometheus` on port 9901 to VMSingle: the `envoy_listener_ssl_*` and `envoy_cluster_ssl_*` counters show handshake and certificate failures. The network policy stays as the other control.

`claude-rc` reads the pages over their `Service`; Elevate writes its tokens into the Secret `claude-elevated-kubeconfigs` in `claude-system` (`rbac.yaml` there), the one cross-namespace write.

### Links in the pages

The pages hold no hostnames. Each `index.html` has `@@OMNI_URL@@`, `@@COCKPIT_URL@@` and `@@DTRACK_URL@@` placeholders that the pod fills from its environment when it serves the file. The values come from the `page-links` ConfigMap (`configMapGenerator` in `kustomization.yaml`); `OMNI_URL` is the exposer address with `%s` for the service prefix.

### Usage page and API

`usage/deployment.yaml` deploys a Redpanda Connect that holds no data: every request becomes PromQL against VictoriaMetrics.
It is exposed through the Omni service exposer (`omni-kube-service-exposer.sidero.dev/*` on `Service/claude-usage`, port
50091, plain HTTP, LAN only, read-only, aggregates only).

| Request | Answer |
|---|---|
| `GET /` | the page (`usage/index.html`: totals, per-day columns by environment, cost and token mix by model, tables) |
| `GET /api/v1/daily?days=30` | cost, tokens, sessions, commits and pull requests per UTC day and environment (2-90 days, today included) |
| `GET /api/v1/breakdown?window=7d` | tokens, cost and lines changed per environment and model (`today`, `7d`, `30d`) |
| `GET /api/v1/decisions?window=7d` | edit tool decisions per environment, tool, decision, language and source (top 50) |
| `GET /healthz` | `ok` |

A failed VMSingle query answers `502`. Query parameters are clamped numbers or picked from a list, never PromQL text.
Only series VMSingle holds are shown. Tokens, cost and lines have a `model` label; sessions, commits, pull requests and active
time do not, so they are per environment only (and so is cost per commit). The page loads Lit from jsDelivr (pinned versions, ES modules), so the browser needs internet access; the numbers are `increase()` over
the window, so the very first export of a new model or environment is not counted.
From `claude-rc`: `curl -s http://claude-usage.cockpit-pages-system.svc/api/v1/summary`.

### Trivy vulnerabilities page and API

`trivy/` is the same pattern as `usage/`: a Redpanda Connect that holds no data and answers each request with PromQL against VictoriaMetrics (`Service/trivy`, port 50099, prefix `trivy`, LAN only, read-only).

| Request | Answer |
|---|---|
| `GET /` | the page (`trivy/index.html`: findings per image, critical and high vulnerabilities) |
| `GET /api/v1/images` | `trivy_image_vulnerabilities` per namespace, image digest and severity, plus the scan age per image |
| `GET /api/v1/vulnerabilities` | critical and high `trivy_vulnerability_id` with title, score and the number of images they are found in |
| `GET /api/v1/priority` | open Dependency-Track findings (the read-only `cockpit-reader` key) ranked KEV first, then EPSS, then CVSS, top 25. Findings marked not affected, false positive or resolved in Dependency-Track are dropped, and so are CVEs that `trivy_vulnerability_id` no longer lists anywhere, because Trivy applies the VEX files and the ignore list and Dependency-Track does not read them (CVE level, so a CVE still live in another image stays). |
| `GET /healthz` | `ok` |

Scan age is `time() - kube_customresource_vulnerabilityreport_created` (kube-state-metrics custom resource state, `k8s/infra/kube-prometheus-stack/`), joined to the trivy series on namespace and report name: the operator recreates the report on every rescan.
Every query takes the `max` or `count` per image digest, because the operator can run twice during a rollout and exports one series per container. A failed query answers `502`.
From `claude-rc`: `curl -s http://trivy.cockpit-pages-system.svc/api/v1/images`.

### Volumes page and API

`volumes/` is the same pattern as `trivy/` (`Service/volumes`, port 50090, prefix `volumes`, LAN only, read-only). The cockpit's Volumes panel links to it ("Open Volumes").

| Request | Answer |
|---|---|
| `GET /` | the page (`volumes/index.html`): summary, the mounted volumes fullest first with days until full, node capacity (LVM volume groups), per storage class, volumes that report no usage, JuiceFS |
| `GET /api/v1/volumes` | flat `kubelet_volume_stats_*` and `kube_persistentvolumeclaim_*` series per PVC, the node it is mounted on, the seconds until full, the last 7 days of usage per volume (one `query_range` point an hour, for the trend line), and `lvm_vg_*` per node and volume group (the Node capacity panel: allocated space, not data written) |
| `GET /api/v1/juicefs` | Garage nodes and quorum, PostgreSQL instances and replication lag in `juicefs-system`: the expressions of the `JuiceFS*` alerts |
| `GET /healthz` | `ok` |

- Seconds until full is `(capacity - used) / deriv(used[12h])` for growing volumes only, and only when it is under 90 days. Runner scratch volumes grow in bursts: read it as a hint.
- Volumes of storage class `juicefs` share one filesystem, so they are left out of the percentages, the table and the cockpit panel's ranking, and listed in the JuiceFS panel instead.
- A metric that does not exist gives an empty list or `null` (the page then says "no metric"), not an error. A failed VMSingle answers `502`.
From `claude-rc`: `curl -s http://volumes.cockpit-pages-system.svc/api/v1/volumes`.

### Garage page and API

`garage/` shows, per Garage cluster, whether it is healthy and whether a volume replacement can move to the next node
([runbook](../../../docs/runbooks/garage-replace-data-volume.md)). One deployment per cluster, sharing the page and pipeline; LAN only, read-only:

| Cluster | Service, prefix | Port |
|---|---|---|
| `juicefs-system` | `garage-juicefs`, `garagejuicefs` | 50100 |
| `garage-system` | `garage-shared`, `garageshared` | 50101 |
| `registry-system` | `garage-registry`, `garagereg` | 50103 |

The cockpit's Garage panel lists both with a link to each, and the Garage volumes on the Volumes page link to their cluster's page.

| Request | Answer |
|---|---|
| `GET /` | the page (`garage/index.html`): the verdict with its checks, per node the data used, resync queue (last hour, time to empty) and errored blocks, repair and scrub progress, block errors, failing workers |
| `GET /api/v1/garage` | the same as JSON: `verdict` (`safe`, `wait`, `unknown`), `checks`, `nodes`, `health`, `workers`, `block_errors` from the Garage admin API v2, and the queue `history` from VMSingle |
| `GET /healthz` | `ok` |

- The verdict is `safe` only when every check passes: all nodes connected, all partitions with quorum, resync queues empty, no resync errors, no node more than 5 % (and 512 MiB) below the fullest, no block repair running, no failing worker. A source that does not answer gives `unknown`, never `safe`. The Pod, claim and Flux gates of the runbook are not checked.
- The resync queue counts blocks scheduled for a later check, so it stays above zero for some minutes after writes.
- Data used is the filesystem of each node's data directory (`GetClusterStatus`).
- Another Garage cluster needs its own deployment with its `GARAGE_*` variables, token (`webhook.yaml`, store and reader in its namespace), network policies and a cockpit row.

**Token.** Each page reads with an admin API token limited to read calls, created in GitOps: External Secrets asks that Garage for it once
(`webhook.yaml` in the cluster's namespace) and keeps it in `Secret/garage-page-token` there, which `ClusterSecretStore/secret-store-<namespace>-page-token`
copies to `cockpit-pages-system`. To replace one, delete that Secret, then remove the old token with `garage admin-token delete`.

### Registry page and API

`registry/` is the same pattern as `volumes/` (`Service/registry`, port 50089, prefix `registry`, LAN only, read-only). The cockpit's Registry panel links to it ("Open Registry"); the page links on to the zot UI.

| Request | Answer |
|---|---|
| `GET /` | the page (`registry/index.html`): images and size per registry with the share of the whole; the registries are always in name order and the images inside each are sorted by size, image name, popularity (requests) or next GC (the repositories with tags due for garbage collection first, then the soonest expiry), ten images show per registry and "Show all" unfolds the rest, so the least requested are at the end of the list |
| `GET /api/v1/registry` | one row per zot repository (name, size, last update) from zot's search API, `total` (the repository count zot reports), its tag count, most recently pushed tag and that tag's size (`newest_size`; the page shows it as "latest" next to the repository total) (zot's `ImageList(repo: "")` returns every tag of every repository in one call, reduced to a count per repository, plus each tag's push, tag and pull times), the `storage.retention` rules and `gc_interval` of the `zot-config` ConfigMap, and the requests zot served per repository in 7 days from Prometheus |
| `GET /healthz` | `ok` |

- A registry is the first path segment of the repository name (`ghcr.io`, `docker.io`, `pr`, ...), so a new upstream appears without a change here.
- Requests are `increase(zot_http_repo_latency_seconds_count[7d])` per repository: manifests and blobs, pulls and zot's own syncs. `zot_repo_downloads_total` is not used because it does not move for kubelet pulls through the mirror (`docs/registry-mirrors.md`). Read the ranking, not the absolute numbers.
- The search call asks for up to 1000 repositories, like the cockpit panel; the page warns when `total` is larger.
- **Next GC.** The page applies the retention rules to the tag times the way zot's garbage collection does (`pkg/retention` in zot): the first policy matching the repository, each tag in the first `keepTags` entry whose patterns match, kept by the count and time rules of that entry. "Due for GC" tags fail all of them and go with the next GC run (`gcInterval`); "next GC in" is when the time rules of the soonest tag run out. A tag kept by a count rule has no time, it goes when newer pushes displace it. Cosign tags and untagged manifests are not looked at. The rules are read at run time from the ConfigMap (`ServiceAccount/registry`, a Role in `registry-system` that gets only `zot-config`), so the page cannot differ from zot's config.
- A failed source is left out of the answer and the page says so. A failed zot gives no repository list; a failed VMSingle gives the list without request counts.
From `claude-rc`: `curl -s http://registry.cockpit-pages-system.svc/api/v1/registry`.


### Registry delete page

Two pods in their own namespaces (`k8s/apps/registry-admin-system/README.md`): the exposed page (`registry-admin-ui-system`, zone `edge`) holds nothing, and the API behind it (`registry-admin-system`, never exposed) holds the zot identity that can delete. The Registry page links to the page when opened through Omni.

### Elevate Claude (break-glass page)

A page behind the Omni exposer (`Service/claude-elevate` in `cockpit-pages-system`, port 50094) that holds no token and forwards its requests to `elevate-api/` here (not exposed; `ServiceAccount/claude-elevate-api` writes the request ConfigMaps): pick a tier, a namespace and a time, approve with a passkey, and Claude gets a short-lived token for
that tier there, as `/etc/elevated/<tier>-<namespace>.kubeconfig` (a Secret mount the kubelet refreshes within about a minute, so no restart: the
Secret has no Reloader annotation, a restart would end the session; use it with `kubectl --kubeconfig`).

Two pods: the page (`claude-elevate`, Redpanda Connect, `elevate/redpanda-connect.yaml`) only writes a request ConfigMap (`elevate-req-<nonce>`, label `claude-elevate/request`) and reads its answer; it has no right to create ServiceAccounts, RoleBindings or tokens. The granter (`claude-elevate-granter`, `images/elevate-granter`, ServiceAccount `claude-elevator`) has no listener for requests: it reads the request ConfigMaps and grants only when the request carries a WebAuthn assertion (ES256, user presence and verification) from a key in `elevate/keys.pem`, signed over the tier, namespace, minutes, nonce and issue time. A request is valid for 120 s and a nonce works once. A revoke needs no signature. Both pods run under gVisor. The admission policy `claude-elevator-configmaps` lets the granter change or delete only `elevate-req-*` ConfigMaps, so it cannot raise its own limit.

| Tier | Role | Max | Grants |
|---|---|---|---|
| `ops` | `claude-ops` | up to 60 min | delete or evict pods, delete StatefulSets (to recreate their PVCs), delete Trivy `vulnerabilityreports` and `sbomreports` (to force a rescan) |
| `assess` | `claude-assess` | up to 15 min | delete Trivy `vulnerabilityreports` and `sbomreports` and nothing else (to force a rescan); opted in by most namespaces that hold Trivy reports |
| `debug` | `claude-debug` | up to 15 min | `pods/exec`, `pods/portforward`, `pods/ephemeralcontainers` |
| `flux` | `claude-flux` | up to 15 min | ask Flux to reconcile a HelmRelease or Kustomization (`reconcile.fluxcd.io/requestedAt`, `forceAt`, `resetAt` annotations only; the admission policy `claude-flux-reconcile-only` rejects any other change) |
| `registry` | `claude-registry` | up to 15 min | nothing: the grant only unlocks the Registry delete page (below); only `registry-admin-system` opts in |
| `storage` | `claude-storage` | up to 15 min | delete PersistentVolumeClaims (both storage classes reclaim with `Delete`: a bound claim loses its data), CloudNativePG `Cluster`s and CDI `DataVolume`s (so Flux recreates them) |

- **Approval.** One grant is one namespace and one passkey prompt (Face ID on an iPhone). The passkey is bound to the page's hostname (the exposer address with the prefix `claudeelevate`), so a new hostname needs a new enrolment. Enrol at `/enroll` on the page: it creates a passkey and prints its public key, which goes into `elevate/keys.pem` in a pull request (one PEM block per key; an empty file refuses every grant). WebAuthn shows the site, not the request, so the prompt does not prove that the page showed what it signed.
- **Opt-in.** A namespace opts in per tier with the label `claude-elevate/<tier>: "true"` in its own manifest (`grep -r claude-elevate/ k8s`). `debug` is only
  set in `adguard-system` and `shelly-mqtt-system` (exec elsewhere could read secrets).
  `flux-system` is managed by the flux-operator, so its labels (`ops`, `flux`) come from a patch in the `FluxInstance`.
- **Expiry.** The token expires on the API server by itself and nothing cleans up afterwards: the ServiceAccount, RoleBinding and kubeconfig key left
  behind hold no valid token, and the next grant replaces them. A revoke deletes the ServiceAccount, which kills its tokens at once.
- **Limits.** The granter, the API server and the admission policies validate. RBAC pins the granter to the five roles and to `claude-elevate-<tier>` objects;
  `claude-elevator-rolebindings` allows only that ServiceAccount, only in an opted-in namespace; `claude-elevator-tokens` caps a token at the tier's
  minutes in `ConfigMap/claude-elevate-limits` (the page reads it too). The granter holds a credential that can grant, bounded by these; `claude-elevate-api`'s ServiceAccount can list namespaces and ServiceAccounts and create and read ConfigMaps in this namespace.
- **Reach.** Only the Omni exposer, the cockpit (page port, to list the active grants; it drops the csrf value) and VMSingle (metrics port) reach the page pod, never `claude-rc`; only the page pod reaches `elevate-api` (VMSingle the metrics port) and only VMSingle (metrics port) reaches the granter. A POST must carry the `csrf` value from the status
  (a hash of the pod's token, which a page on another site cannot read; a header would not do, Connect copies query parameters into the same metadata),
  and requests are handled one at a time.
- **Not offered.** Patching workloads (rollout restarts) and any Flux change beyond the reconcile annotations. `debug` reads whatever a pod in the namespace can
  (mounted Secrets, its ServiceAccount token).
- **Token storage and audit.** The token is plain text in the Secret (readable with `get secrets` in `claude-system`) and in the mount. Requests
  are log lines on the page container and count in `elevate_requests{action,tier}`; the granter logs each answer and counts them in `elevate_granter_requests_total{result}` (no log shipper: `kubectl logs`); who clicked is not recorded.

### Run jobs (CronJobs now)

A page behind the Omni exposer (`Service/jobs` in `cockpit-pages-system`, port 50098) that holds no token and forwards three requests to `jobs-api/` here (not exposed; it holds `ServiceAccount/job-runner` and checks the csrf value and the opt-in label), in its own pod so that the elevator keeps no `jobs` rights. It lists the CronJobs of
the opted-in namespaces with their schedule, time zone, next run (computed in the browser with Croner; Kubernetes reports none) and last run, and runs
one now (`POST /api/v1/jobs`), the way `kubectl create job --from=cronjob/<name>` does. `jobs-api` creates the Job from the CronJob's own template and
owner reference; Claude's tokens get no `jobs` rights. **Show logs** on each job reads the last 300 lines of the newest run's pod (`GET /api/v1/logs?namespace=&cronjob=`;
manual runs included; refreshes every 5 s until the run finishes). Routes and steps: `jobs-api/redpanda-connect.yaml`; the page and its forwarding: `../cockpit-pages-system/jobs/`.

- **Opt-in.** Only namespaces labelled `jobs/run: "true"` (`dependency-track-jobs-system`, `trivy-system`, `juicefs-system`, `registry-system`, `mirror-signer-system`, `egress-test-system`); the page shows each CronJob's one-line description from its
  annotation `jobs/description` (add it to every CronJob in such a namespace) under a short title from `jobs/title` (a few words, for example "Repair Garage blocks (registry)"; the CronJob name is the fallback and is always shown under Schedule and logs). The annotations `jobs/group` (a heading) and
  `jobs/order` (an integer) fix the order: the groups by their lowest order, the jobs of a group by order, then namespace and name; a CronJob without a group goes under "Other", last.
  Two more annotations say how to run one by hand: `jobs/impact` (`light`; `heavy` for a long or data-deleting run; `disruptive` for one that changes the running storage) and `jobs/when` (one sentence: when a manual run makes sense). Set both on every CronJob in an opted-in namespace.
  (The label `jobs/manual: "true"` is a different thing: it marks a CronJob that is suspended on purpose, for the `CronJobSuspended` alert.) The page has one panel per `jobs/group` (the groups by their lowest `jobs/order`, "Other" last) and marks a suspended CronJob "manual only"; a failed job moves to the top of its section, the Run now button is blue (`light`), yellow (`heavy`) or red (`disruptive`), a light job starts on one tap, while a heavy or disruptive one needs a second tap (ignored for the first 0.6 s, 1.5 s when disruptive) and shows its `jobs/when` sentence once armed.
- **Limits.** `ServiceAccount/job-runner` can list namespaces, CronJobs and Jobs (a CronJob counts as running while a Job it owns is unfinished, manual ones included), get a CronJob, list pods, read pod logs and create Jobs, nothing else (the logs route checks the namespace label itself, as a ClusterRole cannot). The admission policy
  `job-runner` allows a Job only in an opted-in namespace, with the manual annotation, one CronJob owner. The policy cannot compare the pod spec
  with the CronJob's, so the pod's token (`create jobs` cluster-wide, gated by that label) is the trust boundary.
- **Reach.** Only the page pod reaches `jobs-api` (VMSingle the metrics port). Only the Omni exposer, the cockpit (page port, read-only status; it drops the csrf value) and VMSingle reach the page, never
  `claude-rc`. A POST must carry the `csrf` value from the status, as on the Elevate page. Starts are log lines and count in `jobs_requests{action}`.

### Zones page and API

`zones/` (`Service/zones`, port 50102, prefix `zones`, read-only; the data comes from `zones-api/`, which holds the token and is not exposed) shows each zone, the namespaces labelled into it, the workloads in them and how each reaches the internet. The cockpit's Dropped traffic panel links to it ("Open Zones").

| Request | Answer |
|---|---|
| `GET /` | the page (`zones/index.html`): a distinct Cilium egress gateway panel (the policies, the gateway nodes with their egress IPs and Ready state, and the workloads that bypass it), the cluster-wide policies, then one card per zone: its rule, namespaces, workloads with their internet access and whether they leave through the gateway or from the node address, the public domains allowed with the workloads that use each, what can reach each zone from the internet and the LAN, and per workload the Hubble flow events to the internet (24 h and last hour) and the traffic the policies denied |
| `GET /api/v1/zones` | namespaces with their `portableinfo.cloud/zone`, workloads (Deployments, StatefulSets, DaemonSets, CronJobs, KubeVirt VMs) with their pod template labels, the Cilium egress rules that can reach the internet (`toFQDNs`, `world` or `all`, public CIDRs) and the ingress rules from outside the cluster (`world`, `all`, the node entities, CIDRs) per policy and endpoint selector, the LoadBalancer Services and the Services the Omni exposer publishes, a `tunnel` flag on workloads with a `cloudflared` container, a `suspended` flag on CronJobs (the page marks them Suspended: they never start on their own), the `CiliumClusterwideNetworkPolicy` objects, Hubble flow events to the internet per source workload, the denied outbound traffic per source namespace and destination name, the `CiliumEgressGatewayPolicy` objects and the nodes labelled `portableinfo.cloud/egress-gateway` with their Ready state |
| `GET /healthz` | `ok` |

- **Page.** An overview table (one row per zone) sits under the egress gateway panel, then one always-open card per zone. Each workload is one row with its egress destinations, route (gateway or node address), flows, failed count (traffic dropped by network policy) and inbound chips, so nothing sits behind a tab or a collapse. Inbound ("from outside") comes first, then Egress ("to the internet"), as two labelled blocks in every row. Workloads with no internet, no inbound and no denied traffic fold into one line under the list. Rows sort by risk weight, then by flows in the chosen window, then by name. The weight is the worst inbound source (Omni login 1, a LoadBalancer reachable from named private ranges 2, from any host outside the cluster such as Traefik, or from the internet through a tunnel or public CIDR 3) plus the egress level (named domains 1, any address 3). A workload with per-destination counts (`flows.byDestination`, read by `destTraffic`) shows a ranked list, busiest first with a bar and the count and the top 5 visible; without counts it shows destination chips sorted by name. A Window switch (1 hour, the default, or 24 hours; kept in the browser's localStorage as `zones.window`) sets the period of the flow, blocked and per-destination counts.
- **Live.** Every request to `zones-api` reads the API server (`ClusterRole/zones-api`: get and list on namespaces, nodes, Services, the workload kinds, Cilium policies and egress gateway policies; no Secrets, no write verbs). Nothing is stored. A list that fails (for example no KubeVirt) comes back empty and is named in `failed`; the page then says it is incomplete.
- **Matching happens in the page.** The page matches each Cilium policy's `endpointSelector` against the pod template labels of the workloads in the namespace, and each gateway policy's selectors against the pod labels, the namespace labels and the namespace name. A selector on the namespace label (`io.cilium.k8s.namespace.labels.*`) and one on `namespaceSelector` both work. A KubeVirt VM carries `kubevirt.io/vm: <name>`.
- **What counts as internet access.** A `toFQDNs` rule is a named domain; `toEntities` `world` or `all` and a `0.0.0.0/0` CIDR are "any address"; a CIDR outside the private ranges is listed as a destination. Rules to endpoints, the cluster entities and private CIDRs do not count. Kubernetes NetworkPolicies, and deny rules are not read. Cluster-wide policies are read: one that allowed the internet would count for every pod it selects, in every zone (today `cilium-health`, `allow-icmp-time-exceeded` and `prometheus-scrape` allow none). A workload shows as leaving "from the node address" when no gateway policy selects it.
- **Zone rules** shown on the cards are fixed text in `index.html` (from `docs/security.md`, *Zones*); the `edge` card lists the edge namespaces of this cluster; those of the `homelab-runners` cluster are not here.
- **Inbound.** Only what can be reached from outside the cluster, not traffic between namespaces or zones. *Internet:* a `cloudflared` container in the pod (the Traefik pod and `harper-pad-admin` run one; the tunnel config is not visible to the API, so the page shows the pod that holds the tunnel, not the hostnames it serves) or a rule that admits a public CIDR. *LAN:* a `LoadBalancer` Service (with its MetalLB address and ports) that selects the workload while its policy admits `world` or `all` (LAN clients count as `world`, `docs/internet-access.md`) or a private CIDR. *Omni login:* a Service with the exposer annotation whose policy admits `host` or `remote-node`; shown on the workload row only. ICMP rules and cluster-wide policies are not counted. A `world` rule with no `LoadBalancer` Service in front of it is not shown. A KubeVirt VM is matched to its Service through the `kubevirt.io/vm` label only.
- **Flows.** `increase(hubble_flows_processed_total{type="Trace", verdict="FORWARDED", destination="reserved:world"}[24h])` and `[1h]` summed by `source`. The Cilium values name a flow's source by workload name only (`sourceContext=workload-name`), so the page matches on the workload name and a name used in two namespaces shares its count. They are Hubble events, not bytes: Hubble has no byte metric, and no metric here names the domains a workload visited (the flow metric's destination is `reserved:world`). Domain names would need the Hubble `dns` metric (`dns:query;ignoreAAAA`) in the Cilium values. "No traffic seen in 24 h" is shown only while the query works.
- **Failed traffic.** `increase(cilium:hubble_drop_policy_denied:total{traffic_direction="egress", destination_workload=""}[24h])` and the same over `[1h]` from VMSingle, the series the cockpit's dropped-traffic panel uses, summed per source namespace and `destination` (the DNS name Cilium knows). A peer without a workload is the internet but also a node, so read it as a hint. The Hubble flow and port metrics are not used: the page does not need them to say what a policy allows. A failed query leaves the list empty and is named in `failed`.
- **No warnings.** The page states facts and raises none: drops are the `CiliumPolicyDenied` alert and the cockpit's dropped-traffic panel, node health the node alerts, and a `core` namespace that reaches the internet the Kyverno policy `core-no-internet-egress`.
- **Reach.** The Omni exposer, `claude-rc` and VMSingle (metrics port). The cockpit has no Zones panel; its Dropped traffic panel links here.
