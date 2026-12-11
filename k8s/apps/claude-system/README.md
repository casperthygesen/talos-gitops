# claude-system

Claude Code **Remote Control** with read-only cluster access and an egress whitelist. The pod runs
`claude remote-control` under your own claude.ai login (stored on a PVC), so the session appears at
claude.ai/code. No admin settings or environment key are needed. Docs: <https://code.claude.com/docs/en/remote-control>.

| File | What |
|---|---|
| `rbac.yaml` | ServiceAccount `claude`; built-in `view` (no Secrets) plus read-only access to nodes, storage, CRDs and the CRD groups in use (including MetalLB, the ARC runner resources, the trivy-operator reports, External Secrets and the Renovate operator). No write verbs, no `pods/exec` |
| `clusterrole-elevated.yaml` | The break-glass ClusterRoles `claude-ops`, `claude-debug`, `claude-storage` and `claude-flux`; nothing binds them by default |
| `elevate/` | The "Elevate Claude" page (below): a Redpanda Connect pod, its RBAC, limits and admission policies |
| `jobs/` | The "Run jobs" page (below): a Redpanda Connect pod with its own ServiceAccount, RBAC and admission policy |
| `prometheusrule.yaml` | The recorded expiry date of the Omni service account key as a metric series, and the warning (30 days) and critical (7 days) alerts on it |
| `networkpolicy.yaml` | Cilium default deny, then DNS, the Kubernetes API and TCP 443 to the hosts Claude Code needs |
| `githubaccesstoken.yaml` | External Secrets `GithubAccessToken` generator |
| `externalsecret.yaml` | ExternalSecret that writes the one-hour GitHub App installation token into `claude-github-token` every 30 minutes |
| `deployment.yaml` | `claude-rc`: idles until a login exists, then runs `claude remote-control`; non-root, read-only root filesystem |
| `claude-md/CLAUDE.md` | The only `CLAUDE.md` (user-level and repo notes together), generated into the `claude-md` ConfigMap by `kustomization.yaml` and symlinked to `~/.claude/CLAUDE.md` at pod start. Edit it in Git; the ConfigMap name hash rolls the pod |
| `claude-md/skills/<name>/SKILL.md` | Task-specific runbooks split out of `CLAUDE.md`, generated into the `claude-skills` ConfigMap and mounted at `/etc/claude-skills` (items map each key to `<name>/SKILL.md`); copied into `~/.claude/skills/` at pod start |
| `usage/` | Usage page and JSON API out: `deployment.yaml`, `service.yaml`, and `podmonitor.yaml` for the Redpanda Connect; `redpanda-connect.yaml` (PromQL behind each endpoint), `index.html` (the page) |
| `trivy/` | Trivy vulnerabilities page and JSON API out: `deployment.yaml`, `service.yaml`, `podmonitor.yaml`; `redpanda-connect.yaml` (PromQL behind each endpoint), `index.html` (the page) |
| `registry/` | Registry page and JSON API out (zot repositories per registry: images, size, requests): `deployment.yaml`, `service.yaml`, `podmonitor.yaml`; `redpanda-connect.yaml`, `index.html` |
| `volumes/` | Volumes page and JSON API out (all PVCs, per storage class, JuiceFS health): `deployment.yaml`, `service.yaml`, `podmonitor.yaml`; `redpanda-connect.yaml`, `index.html` |
| `garage/` | Garage page and JSON API out (the checks of a Garage volume replacement): `deployment.yaml`, `service.yaml`, `podmonitor.yaml`, `externalsecret.yaml`; `redpanda-connect.yaml`, `index.html` |
| `pvc.yaml` | `claude-home-lvm` (10Gi) holds the login (`/home/claude`); delete it to sign out. `claude-workspace-lvm` (50Gi) is `/workspace`. The `claude-urlshare` request index and stored pages are in the `urlshare` bucket of the shared Garage (`k8s/apps/garage-system/`), not a PVC |
| `../../../images/claude-runner/` | Image: Anthropic publishes none, so this wraps the `claude` binary (checksum verified) plus `kubectl`, `gh`, `crane`, `talosctl`, the Flux MCP server and a git credential helper |

## 1. Build the image

A merge that changes `images/claude-runner/**`, the weekly rebuild or a manual run of **Build and release the Claude runner image** publishes
`ghcr.io/casperthygesen/talos-gitops/claude-runner:<Claude Code version>-<date>.<run>` and a release `claude-<that tag>`. Put that tag, pinned by digest,
in `deployment.yaml`. Renovate bumps `CLAUDE_CODE_VERSION` in the Dockerfile; the checksum is read from the release manifest at build time
(checksum: `https://downloads.claude.ai/claude-code-releases/<version>/manifest.json`, `linux-x64-musl`).

## 2. GitHub access for git

The pod reads a token from the Secret `claude-github-token` and hands it to git for `github.com` only
(the image's `gh` wrapper reads the same file, so the pod can push branches and open PRs; `api.github.com` is in the egress allowlist). A GitHub App keeps that Secret
fresh, with a token that expires every hour.

`githubaccesstoken.yaml` has External Secrets sign a JWT with the App's private key and exchange it for a
one-hour installation token, with everything the App was granted on the repositories it is installed on (the request is not narrowed,
so scope it in the App's settings). `externalsecret.yaml` writes that short-lived token to the Secret mounted by the pod.

1. Create the App (GitHub: Settings > Developer settings > GitHub Apps > New). Repository permissions:
   **Contents: read and write**, **Pull requests: read and write**, **Workflows: read and write**,
   **Metadata: read**. Leave everything else off. **Workflows** lets the App push changes under
   `.github/workflows/`; turn it off in the App's settings to forbid that. Untick "Webhook active". Never make it a bypass actor in a ruleset.
2. Generate a private key (downloads a `.pem`), install the App only on the repositories Claude should reach, and note the
   **App ID** (App settings page) and the **installation ID** (the number at the end of the installation's
   URL, `https://github.com/settings/installations/<id>`).
3. Create the credentials Secret `claude-github-app` as a SOPS-encrypted file in `k8s/infra/secret-store/` (command and key rotation: "Secrets (SOPS)" in the root `readme.md`); an ExternalSecret copies it into `claude-system`.

4. The first token is created when External Secrets syncs (within a minute of the apps reconciling). Check it:

```sh
kubectl -n claude-system get externalsecret claude-github-token   # STATUS SecretSynced, READY True
kubectl -n claude-system get secret claude-github-token
```

If it is not ready, `kubectl -n claude-system describe externalsecret claude-github-token` shows the error (a wrong App ID,
installation ID or key, or api.github.com blocked: see the `cilium-drops` skill). Git pushes fail until the Secret exists (the pod itself starts without it).

### Pull token for private images

`crane` in the pod reads private ghcr.io packages through a Docker config from the Secret `ghcr-pull`, mounted at
`/etc/registry-auth/config.json` with `DOCKER_CONFIG=/etc/registry-auth`. Create it as a SOPS-encrypted file in `k8s/infra/secret-store/` (command and rotation: "Secrets (SOPS)" in the root `readme.md`; an ExternalSecret copies it into `claude-system`) from a token that has
**only `read:packages`**, so the pod can read but never push (the pod starts without it).

## 3. Sign in once

The pod idles and logs "not logged in" until a login exists:

```sh
kubectl -n claude-system exec -it deploy/claude-rc -- claude
```

Run `/login`, open the URL on your own machine, paste the code back, then `/exit`. Within 30 seconds the
pod starts `claude remote-control` and the session appears at <https://claude.ai/code>. The login and
its token refreshes stay on the PVC, so restarts need no new login. To sign out, delete the
`claude-home-lvm` PVC. The PVC holds your login: anyone with node access can act as you.

## Flux MCP server

The image carries `flux-operator-mcp` (<https://fluxcd.control-plane.io/mcp/>). The deployment registers it as the
user-scoped MCP server `flux` at every start, in read-only mode (`--read-only`: no reconcile, suspend, resume or
apply tools). It uses the pod's in-cluster ServiceAccount, so it can read no more than `rbac.yaml` allows. Check
with `claude mcp list` in the pod. No egress change is needed, it only talks to the Kubernetes API.

## Cloudflare MCP server

The deployment registers Cloudflare's API MCP server (`https://mcp.cloudflare.com/mcp`, see
<https://developers.cloudflare.com/agents/model-context-protocol/mcp-servers-for-cloudflare/>) as the user-scoped MCP server
`cloudflare` at every start, when the Secret `claude-cloudflare` exists. It authenticates with the key `CLOUDFLARE_API_TOKEN` as a
bearer token. Read-only is enforced by the token, not by the MCP server (which can also make changes): create it with Read
permissions only (for example Zone:Read, DNS:Read, Analytics:Read), scoped to the account or zones to expose, never Edit.

The Secret is SOPS-encrypted (root `readme.md`). The header holds the literal `${CLOUDFLARE_API_TOKEN}`, which Claude Code
expands when it connects, so the token is not written to `~/.claude.json` on the PVC. To rotate, edit the Secret with `sops edit`
and restart the pod. Egress: `mcp.cloudflare.com` only. Check with `claude mcp list` in the pod.

## talosctl (read-only, through Omni)

The image carries `talosctl`. The Talos API is reached through Omni, so the credential is an Omni service account with
the **Reader** role, not a Talos client certificate. If the Secret `omni-service-account` exists, the deployment passes `OMNI_ENDPOINT`
and `OMNI_SERVICE_ACCOUNT_KEY` to the pod; `talosctl` reads the key from the environment and the config from `$TALOSCONFIG`
(`/home/claude/.talos/config`), which the start script writes from `OMNI_ENDPOINT` and the service account name `claude-rc-pod`
(the image has no `omnictl`; rename the account and the `identity:` line in the deployment together). Egress: the Omni endpoint only. Check in the pod:

```sh
talosctl -n <node-ip> get links     # works
talosctl -n <node-ip> reboot        # PermissionDenied
```

**Create** the service account on your machine with `omnictl serviceaccount create claude-rc-pod --role Reader --use-user-role=false --ttl 8760h`
(the key is shown once), then store it in `omni-service-account.enc.yaml` as the keys `OMNI_SERVICE_ACCOUNT_KEY` and `OMNI_ENDPOINT` ("Secrets (SOPS)" in the root `readme.md`).
**Renew** before the key expires (TTL 365 days; `prometheusrule.yaml` alerts 30 and 7 days before the date recorded there, so
update that date to the new expiry in the same PR): `omnictl serviceaccount renew claude-rc-pod --ttl 8760h`, put the new key in the Secret and merge. Reloader
(or a manual restart) rolls the pod. The pod then holds a credential for the node-management plane next to the claude.ai login and
the GitHub token, and node files and logs read with `talosctl` are input Claude acts on, so keep the role at Reader.

## Check what the pod can and cannot do

```sh
SA=system:serviceaccount:claude-system:claude
kubectl auth can-i list pods -A --as=$SA                          # yes
kubectl auth can-i list clusters.postgresql.cnpg.io -A --as=$SA   # yes
kubectl auth can-i get secrets -A --as=$SA                        # no
kubectl auth can-i delete pods -A --as=$SA                        # no
kubectl auth can-i create pods/exec -A --as=$SA                   # no
```

Anything the pod reads from the cluster (logs, events, annotations) is input Claude acts on, so keep
the App installed only on the repositories Claude needs and its permissions minimal; the token is not narrowed beyond that. The `claude` ServiceAccount cannot read Secrets through the
API, but the GitHub token and your claude.ai login are in this pod, so treat the pod as holding both.

## Usage telemetry

Claude Code exports OpenTelemetry metrics (tokens, cost, sessions, lines of code, commits, pull requests, active time) from
`claude-rc` and from the Claude VM ([homeserver-bootc](https://github.com/casperthygesen/homeserver-bootc)) straight into the
cluster VMSingle, through its OTLP endpoint (`/opentelemetry/v1/metrics`).
Both send `environment=<name>` as a resource attribute (`claude-k8s-helper`, `claude-vm`), which is promoted to a label.

Both senders set exactly these variables (`claude-rc` in `deployment.yaml`, the VM in homeserver-bootc `managed-settings.json`, except for the endpoint);
only the endpoint and the environment name differ:

| Variable | Value | Why |
|---|---|---|
| `CLAUDE_CODE_ENABLE_TELEMETRY` | `1` | switches the exporter on; independent of `DISABLE_TELEMETRY=1` (Datadog and error reporting) |
| `OTEL_METRICS_EXPORTER` | `otlp` | |
| `OTEL_EXPORTER_OTLP_PROTOCOL` | `http/protobuf` | VMSingle takes protobuf only |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | VM: `http://otel.portableinfo.cloud/opentelemetry` (written to `/etc/claude-code/vm.env` by the VM's cloud-init in `k8s/virtualmachines/claude-vm/externalsecret.yaml`, not part of the image); `claude-rc`: `http://vmsingle-vm.victoria-metrics-system.svc.cluster.local:8428/opentelemetry` | Claude Code appends `/v1/metrics`; the pod stays inside the cluster, so its telemetry does not depend on Cloudflare DNS or the load balancer address |
| `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE` | `delta` | the default is cumulative, and with `session_id` off several `claude` processes (the VM has several sessions and two users) would write the same series with different totals; deltas add up |
| `OTEL_RESOURCE_ATTRIBUTES` | `environment=claude-k8s-helper` / `claude-vm` | promoted to a label |
| `OTEL_METRICS_INCLUDE_SESSION_ID` | `false` | see the labels note below |
| `OTEL_METRICS_INCLUDE_ACCOUNT_UUID` | `false` | constant, so no use as a label |

- **Receiver:** `otel.portableinfo.cloud` is a Cloudflare A record `otel` -> `192.168.1.243` (DNS only): the MetalLB address of
  `vmsingle-otlp-lb`, plain HTTP on 80, because the VM's egress gateway forwards HTTP by `Host`. LAN only, no ingress, no
  authentication; the same Service reaches the whole VMSingle HTTP API. `claude-rc` uses the in-cluster service instead (its
  policy allows VMSingle on 8429).
- **Delta counters:** VMSingle stores them as sent, so a restart loses nothing; read them with `sum_over_time()`, not `increase()`.
  Deduplication and downsampling must stay off for them.
- **Names:** the OTel names keep their dots, `claude_code.token.usage{environment,model,type}` and
  `claude_code.cost.usage{environment,model}` (USD), and the other `claude_code.*` metrics, all with `environment`.
  The dotted names need the `{__name__="..."}` selector. Example, USD per day: `sum by (environment,model)(sum_over_time({__name__="claude_code.cost.usage"}[1d]))`. Samples newer than 30 s are not
  queryable yet (`-search.latencyOffset`).
- **Retention:** 30 days on a 20Gi volume (`retentionSize` 16GiB). To afford it, histogram buckets are dropped from the apiserver,
  kubelet and Dependency-Track scrapes (they were 104k of 193k series); `_sum` and `_count` stay, percentiles of those are gone.
  The volume is a real 20Gi `lvm-fast` volume (expandable online); watch the `openebs-lvm-alerts` for the volume group.
- Claude Code sends its attributes on every datapoint and VMSingle keeps them all as labels: besides `environment`, `model` and
  `type` also `user_email`, `user_id`, `organization_id`, `terminal_type`, `effort` and `query_source`. They are kept: with one or two
  users they cost nothing, and they allow a per-user split. `session_id` and `user_account_uuid` are switched off with
  `OTEL_METRICS_INCLUDE_SESSION_ID=false` and `OTEL_METRICS_INCLUDE_ACCOUNT_UUID=false`, for accuracy rather than size: every session
  would be its own cumulative series, `increase()` cannot see the first export of a series, and a session that exports once or twice
  would count as zero.
  The usage API always sums by `environment`, so it is unaffected by the extra labels.

### Usage page and API

`usage/deployment.yaml` deploys a Redpanda Connect that holds no data: every request becomes PromQL against VictoriaMetrics.
It is exposed through the Omni service exposer (`omni-kube-service-exposer.sidero.dev/*` on `Service/claude-usage`, port
50091, plain HTTP, LAN only, read-only, aggregates only).

| Request | Answer |
|---|---|
| `GET /` | the page (`usage/index.html`: totals, per-day columns by environment, cost and token mix by model, tables) |
| `GET /api/v1/summary` | today (since 00:00 UTC), 7d and 30d: total and per environment |
| `GET /api/v1/daily?days=30` | cost, tokens, sessions, commits and pull requests per UTC day and environment (2-90 days, today included) |
| `GET /api/v1/breakdown?window=7d` | tokens, cost and lines changed per environment and model (`today`, `7d`, `30d`) |
| `GET /api/v1/decisions?window=7d` | edit tool decisions per environment, tool, decision, language and source (top 50) |
| `GET /healthz` | `ok` |

A failed VMSingle query answers `502`. Query parameters are clamped numbers or picked from a list, never PromQL text.
Only series VMSingle holds are shown. Tokens, cost and lines have a `model` label; sessions, commits, pull requests and active
time do not, so they are per environment only (and so is cost per commit). The page loads Lit from jsDelivr (pinned versions, ES modules), so the browser needs internet access; the numbers are `increase()` over
the window, so the very first export of a new model or environment is not counted.
From `claude-rc`: `curl -s http://claude-usage.claude-system.svc/api/v1/summary`.

### Trivy vulnerabilities page and API

`trivy/` is the same pattern as `usage/`: a Redpanda Connect that holds no data and answers each request with PromQL against VictoriaMetrics (`Service/claude-trivy`, port 50099, prefix `claudetrivy`, LAN only, read-only).

| Request | Answer |
|---|---|
| `GET /` | the page (`trivy/index.html`: findings per image, critical and high vulnerabilities) |
| `GET /api/v1/images` | `trivy_image_vulnerabilities` per namespace, image digest and severity, plus the scan age per image |
| `GET /api/v1/vulnerabilities` | critical and high `trivy_vulnerability_id` with title, score and the number of images they are found in |
| `GET /api/v1/priority` | open Dependency-Track findings (the `claude-triage` key) ranked KEV first, then EPSS, then CVSS, top 25. Findings marked not affected, false positive or resolved in Dependency-Track are dropped, and so are CVEs that `trivy_vulnerability_id` no longer lists anywhere, because Trivy applies the VEX files and the ignore list and Dependency-Track does not read them (CVE level, so a CVE still live in another image stays). |
| `GET /healthz` | `ok` |

Scan age is `time() - kube_customresource_vulnerabilityreport_created` (kube-state-metrics custom resource state, `k8s/infra/kube-prometheus-stack/`), joined to the trivy series on namespace and report name: the operator recreates the report on every rescan.
Every query takes the `max` or `count` per image digest, because the operator can run twice during a rollout and exports one series per container. A failed query answers `502`.
From `claude-rc`: `curl -s http://claude-trivy.claude-system.svc/api/v1/images`.

### Volumes page and API

`volumes/` is the same pattern as `trivy/` (`Service/claude-volumes`, port 50090, prefix `claudevolumes`, LAN only, read-only). The cockpit's Volumes panel links to it ("Open Volumes").

| Request | Answer |
|---|---|
| `GET /` | the page (`volumes/index.html`): summary, the mounted volumes fullest first with days until full, node capacity (LVM volume groups), per storage class, volumes that report no usage, JuiceFS |
| `GET /api/v1/volumes` | flat `kubelet_volume_stats_*` and `kube_persistentvolumeclaim_*` series per PVC, the node it is mounted on, the seconds until full, the last 7 days of usage per volume (one `query_range` point an hour, for the trend line), and `lvm_vg_*` per node and volume group (the Node capacity panel: allocated space, not data written) |
| `GET /api/v1/juicefs` | Garage nodes and quorum, PostgreSQL instances and replication lag in `juicefs-system`: the expressions of the `JuiceFS*` alerts |
| `GET /healthz` | `ok` |

- Seconds until full is `(capacity - used) / deriv(used[12h])` for growing volumes only, and only when it is under 90 days. Runner scratch volumes grow in bursts: read it as a hint.
- Volumes of storage class `juicefs` share one filesystem, so they are left out of the percentages, the table and the cockpit panel's ranking, and listed in the JuiceFS panel instead.
- A metric that does not exist gives an empty list or `null` (the page then says "no metric"), not an error. A failed VMSingle answers `502`.
From `claude-rc`: `curl -s http://claude-volumes.claude-system.svc/api/v1/volumes`.

### Garage page and API

`garage/` shows, per Garage cluster, whether it is healthy and whether a volume replacement can move to the next node
([runbook](../../../docs/runbooks/garage-replace-data-volume.md)). One deployment per cluster, sharing the page and pipeline; LAN only, read-only:

| Cluster | Service, prefix | Port |
|---|---|---|
| `juicefs-system` | `claude-garage-juicefs`, `claudegaragejuicefs` | 50100 |
| `garage-system` | `claude-garage-shared`, `claudegarageshared` | 50101 |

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
copies to `claude-system`. To replace one, delete that Secret, then remove the old token with `garage admin-token delete`.

### Registry page and API

`registry/` is the same pattern as `volumes/` (`Service/claude-registry`, port 50089, prefix `clauderegistry`, LAN only, read-only). The cockpit's Registry panel links to it ("Open Registry"); the page links on to the zot UI.

| Request | Answer |
|---|---|
| `GET /` | the page (`registry/index.html`): images and size per registry with the share of the whole; the registries are always in name order and the images inside each are sorted by size, image name, popularity (requests) or next GC (the repositories with tags due for garbage collection first, then the soonest expiry), ten images show per registry and "Show all" unfolds the rest, so the least requested are at the end of the list |
| `GET /api/v1/registry` | one row per zot repository (name, size, last update) from zot's search API, `total` (the repository count zot reports), its tag count and most recently pushed tag (zot's `ImageList(repo: "")` returns every tag of every repository in one call, reduced to a count per repository, plus each tag's push, tag and pull times), the `storage.retention` rules and `gc_interval` of the `zot-config` ConfigMap, and the requests zot served per repository in 7 days from Prometheus |
| `GET /healthz` | `ok` |

- A registry is the first path segment of the repository name (`ghcr.io`, `docker.io`, `pr`, ...), so a new upstream appears without a change here.
- Requests are `increase(zot_http_repo_latency_seconds_count[7d])` per repository: manifests and blobs, pulls and zot's own syncs. `zot_repo_downloads_total` is not used because it does not move for kubelet pulls through the mirror (`docs/registry-mirrors.md`). Read the ranking, not the absolute numbers.
- The search call asks for up to 1000 repositories, like the cockpit panel; the page warns when `total` is larger.
- **Next GC.** The page applies the retention rules to the tag times the way zot's garbage collection does (`pkg/retention` in zot): the first policy matching the repository, each tag in the first `keepTags` entry whose patterns match, kept by the count and time rules of that entry. "Due for GC" tags fail all of them and go with the next GC run (`gcInterval`); "next GC in" is when the time rules of the soonest tag run out. A tag kept by a count rule has no time, it goes when newer pushes displace it. Cosign tags and untagged manifests are not looked at. The rules are read at run time from the ConfigMap (`ServiceAccount/claude-registry`, a Role in `registry-system` that gets only `zot-config`), so the page cannot differ from zot's config.
- A failed source is left out of the answer and the page says so. A failed zot gives no repository list; a failed VMSingle gives the list without request counts.
From `claude-rc`: `curl -s http://claude-registry.claude-system.svc/api/v1/registry`.

## Agent helpers

The Update VMs page (`vm-upgrade/`), the share URLs page (`urlshare/`) and the cockpit (`cockpit/`) run in `agents-helpers-system` (`../agents-helpers/`, [README](../agents-helpers/README.md)): they reach the internet, so they are kept out of this namespace.

### Elevate Claude (break-glass page)

A page behind the Omni exposer (`Service/claude-elevate`, port 50094): pick a tier, namespaces and a time, and Claude gets a short-lived token for
that tier there, as `/etc/elevated/<tier>-<namespace>.kubeconfig` (a Secret mount the kubelet refreshes within about a minute, so no restart: the
Secret has no Reloader annotation, a restart would end the session; use it with `kubectl --kubeconfig`). One Redpanda Connect container calls the
Kubernetes API with the pod's own token; the routes and steps are in the pipeline, `elevate/redpanda-connect.yaml`.

| Tier | Role | Max | Grants |
|---|---|---|---|
| `ops` | `claude-ops` | up to 60 min | delete or evict pods, delete StatefulSets (to recreate their PVCs), delete Trivy `vulnerabilityreports` and `sbomreports` (to force a rescan) |
| `assess` | `claude-assess` | up to 15 min | delete Trivy `vulnerabilityreports` and `sbomreports` and nothing else (to force a rescan); opted in by most namespaces that hold Trivy reports |
| `debug` | `claude-debug` | up to 15 min | `pods/exec`, `pods/portforward`, `pods/ephemeralcontainers` |
| `flux` | `claude-flux` | up to 15 min | ask Flux to reconcile a HelmRelease or Kustomization (`reconcile.fluxcd.io/requestedAt`, `forceAt`, `resetAt` annotations only; the admission policy `claude-flux-reconcile-only` rejects any other change) |
| `storage` | `claude-storage` | up to 15 min | delete PersistentVolumeClaims (both storage classes reclaim with `Delete`: a bound claim loses its data), CloudNativePG `Cluster`s and CDI `DataVolume`s (so Flux recreates them) |

- **Opt-in.** A namespace opts in per tier with the label `claude-elevate/<tier>: "true"` in its own manifest (`grep -r claude-elevate/ k8s`). `debug` is only
  set in `adguard-system` and `shelly-mqtt-system` (exec elsewhere could read secrets), and `external-dns-system` has `ops` only, since exec there could read the DNS API token.
  `flux-system` is managed by the flux-operator, so its labels (`ops`, `flux`) come from a patch in the `FluxInstance`.
- **Expiry.** The token expires on the API server by itself and nothing cleans up afterwards: the ServiceAccount, RoleBinding and kubeconfig key left
  behind hold no valid token, and the next grant replaces them. A revoke deletes the ServiceAccount, which kills its tokens at once.
- **Limits.** The API server validates. RBAC pins the pod to the five roles and to `claude-elevate-<tier>` objects;
  `claude-elevator-rolebindings` allows only that ServiceAccount, only in an opted-in namespace; `claude-elevator-tokens` caps a token at the tier's
  minutes in `ConfigMap/claude-elevate-limits` (the page reads it too). The page container holds a credential that can grant, bounded by these.
- **Reach.** Only the Omni exposer, the cockpit (page port, to list the active grants; it drops the csrf value) and VMSingle (metrics port) reach the pod, never `claude-rc`. A POST must carry the `csrf` value from the status
  (a hash of the pod's token, which a page on another site cannot read; a header would not do, Connect copies query parameters into the same metadata),
  and requests are handled one at a time.
- **Not offered.** Patching workloads (rollout restarts) and any Flux change beyond the reconcile annotations. `debug` reads whatever a pod in the namespace can
  (mounted Secrets, its ServiceAccount token).
- **Token storage and audit.** The token is plain text in the Secret (readable with `get secrets` in `claude-system`) and in the mount. Grants and
  revokes are log lines on the container (no log shipper: `kubectl logs`) and count in `elevate_requests{action,tier}`; who clicked is not recorded.

### Run jobs (CronJobs now)

A page behind the Omni exposer (`Service/claude-jobs`, port 50098), in its own pod so that the elevator keeps no `jobs` rights. It lists the CronJobs of
the opted-in namespaces with their schedule, time zone, next run (computed in the browser with Croner; Kubernetes reports none) and last run, and runs
one now (`POST /api/v1/jobs`), the way `kubectl create job --from=cronjob/<name>` does. The pod creates the Job from the CronJob's own template and
owner reference; Claude's tokens get no `jobs` rights. **Show logs** on each job reads the last 300 lines of the newest run's pod (`GET /api/v1/logs?namespace=&cronjob=`;
manual runs included; refreshes every 5 s until the run finishes). Routes and steps: `jobs/redpanda-connect.yaml`.

- **Opt-in.** Only namespaces labelled `claude-jobs/run: "true"` (`dependency-track-system`, `trivy-system`, `juicefs-system`, `registry-system`); the page shows each CronJob's one-line description from its
  annotation `claude-jobs/description` (add it to every CronJob in such a namespace). The annotations `claude-jobs/group` (a heading) and
  `claude-jobs/order` (an integer) fix the order: the page lists the groups by their lowest order, the jobs of a group by order, then namespace and name; a CronJob without a group goes under "Other", last.
- **Limits.** `ServiceAccount/claude-job-runner` can list namespaces, CronJobs and Jobs (a CronJob counts as running while a Job it owns is unfinished, manual ones included), get a CronJob, list pods, read pod logs and create Jobs, nothing else (the logs route checks the namespace label itself, as a ClusterRole cannot). The admission policy
  `claude-job-runner` allows a Job only in an opted-in namespace, with the manual annotation, one CronJob owner. The policy cannot compare the pod spec
  with the CronJob's, so the pod's token (`create jobs` cluster-wide, gated by that label) is the trust boundary.
- **Reach.** Only the Omni exposer, the cockpit (page port, read-only status; it drops the csrf value) and VMSingle (metrics port) reach the pod, never
  `claude-rc`. A POST must carry the `csrf` value from the status, as on the Elevate page. Starts are log lines and count in `jobs_requests{action}`.

### Claude usage from the pod

`claude remote-control` is a server without a terminal UI, so its sessions never run a `statusLine`. The `usage-poller` container of
`claude-rc` instead asks `GET https://api.anthropic.com/api/oauth/usage`, the endpoint behind Claude Code's `/usage`, every 5 minutes (`generate.interval` in `usage-poller/redpanda-connect.yaml`)
with the login on `claude-home`, mounted read-only. It is a Redpanda Connect pipeline (`usage-poller/redpanda-connect.yaml`) that exports the windows as gauges
on `:4195/metrics`, which VMSingle scrapes (`PodMonitor/claude-rc`, the `prometheus-scrape` label opens the port): `claude_plan_used_percent{window}`,
`claude_plan_resets_at_seconds{window}` with `window` `five_hour` or `seven_day`, and `claude_plan_usage_polled_timestamp_seconds`. The cockpit reads them with
PromQL, so every replica shows the same values, a restart loses nothing and VMSingle keeps the history. The pipeline logs the percentages of each poll; a
failed poll logs the reason and the gauges keep the last values.

Caveats: the endpoint is undocumented (its `anthropic-beta` header is an internal detail) and can change. A long-lived `claude setup-token` token answers
403 there (tested), so only the login can be used. The poller never refreshes the token: Claude Code does that in place, so while the login is expired the
poll logs `poll failed: unexpected response code: 401` and the panel goes stale after 6 hours. Check with `kubectl -n claude-system logs deploy/claude-rc -c usage-poller`.

Check after Flux applied it:

```sh
kubectl -n agents-helpers-system get pods -l app=claude-cockpit
kubectl -n claude-system logs deploy/claude-rc -c usage-poller --tail=3                 # "polled" every 5 minutes
kubectl -n agents-helpers-system port-forward deploy/claude-cockpit 8080:8080                # needs a human kubeconfig: agents-helpers-system is not opted in to an elevate tier
curl -s localhost:8080/api/v1/status | jq 'keys, .meta'                               # meta.workflow.failed names a source that did not answer
```
