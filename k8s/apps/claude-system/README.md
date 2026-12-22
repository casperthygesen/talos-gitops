# claude-system

Claude Code **Remote Control** with read-only cluster access and an egress whitelist. The pod runs
`claude remote-control` under your own claude.ai login (stored on a PVC), so the session appears at
claude.ai/code. No admin settings or environment key are needed. Docs: <https://code.claude.com/docs/en/remote-control>.

| File | What |
|---|---|
| `rbac.yaml` | ServiceAccount `claude`; built-in `view` (no Secrets) plus read-only access to nodes, storage, CRDs and the CRD groups in use (including MetalLB, the ARC runner resources, the trivy-operator reports, External Secrets and the Renovate operator). No write verbs, no `pods/exec` |
| `clusterrole-elevated.yaml` | The break-glass ClusterRoles `claude-ops`, `claude-debug`, `claude-storage` and `claude-flux`; nothing binds them by default |
| `elevate/` | The "Elevate Claude" page (below): a Redpanda Connect pod, its RBAC, limits and admission policies |
| `jobs-api/` | The API behind the "Run jobs" page (below): a Redpanda Connect pod with its own ServiceAccount, RBAC and admission policy |
| `prometheusrule.yaml` | The recorded expiry date of the Omni service account key as a metric series, and the warning (30 days) and critical (7 days) alerts on it |
| `networkpolicy.yaml` | Cilium default deny, then DNS, the Kubernetes API and TCP 443 to the hosts Claude Code needs |
| `externalsecret.yaml` | ExternalSecret that copies the one-hour GitHub App installation token into `claude-github-token` every 30 minutes, read from `github-tokens-system` |
| `deployment.yaml` | `claude-rc`: idles until a login exists, then runs `claude remote-control`; non-root, read-only root filesystem |
| `claude-md/CLAUDE.md` | The only `CLAUDE.md` (user-level and repo notes together), generated into the `claude-md` ConfigMap by `kustomization.yaml` and symlinked to `~/.claude/CLAUDE.md` at pod start. Edit it in Git; the ConfigMap name hash rolls the pod |
| `claude-md/skills/<name>/SKILL.md` | Task-specific runbooks split out of `CLAUDE.md`, generated into the `claude-skills` ConfigMap and mounted at `/etc/claude-skills` (items map each key to `<name>/SKILL.md`); copied into `~/.claude/skills/` at pod start |
| `pvc.yaml` | `claude-home-lvm` (10Gi) holds the login (`/home/claude`); delete it to sign out. `claude-workspace-lvm` (50Gi) is `/workspace`. The `urlshare` request index and stored pages are in the `urlshare` bucket of the shared Garage (`k8s/apps/garage-system/`), not a PVC |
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

The generator in `k8s/infra/github-tokens-system/githubaccesstoken.yaml` has External Secrets sign a JWT with the App's private key and exchange it for a
one-hour installation token, with everything the App was granted on the repositories it is installed on (the request is not narrowed,
so scope it in the App's settings). The private key stays in `github-tokens-system`; `externalsecret.yaml` here copies only the token into the Secret mounted by the pod.

1. Create the App (GitHub: Settings > Developer settings > GitHub Apps > New). Repository permissions:
   **Contents: read and write**, **Pull requests: read and write**, **Workflows: read and write**,
   **Metadata: read**. Leave everything else off. **Workflows** lets the App push changes under
   `.github/workflows/`; turn it off in the App's settings to forbid that. Untick "Webhook active". Never make it a bypass actor in a ruleset.
2. Generate a private key (downloads a `.pem`), install the App only on the repositories Claude should reach, and note the
   **App ID** (App settings page) and the **installation ID** (the number at the end of the installation's
   URL, `https://github.com/settings/installations/<id>`).
3. Create the credentials Secret `claude-github-app` as a SOPS-encrypted file in `k8s/infra/secret-store/` (command and key rotation: "Secrets (SOPS)" in the root `readme.md`); an ExternalSecret copies it into `github-tokens-system`.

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

## Grafana MCP server

The image carries `mcp-grafana` (<https://github.com/grafana/mcp-grafana>). If the Secret `claude-grafana` exists, the deployment registers it as the
user-scoped MCP server `grafana` at every start, **with its write tools** (create and change dashboards, folders, alert rules, annotations), so Claude can draft dashboards.
It talks to the in-cluster Grafana (`GRAFANA_URL`), which has the login form disabled and Keycloak sign-in only, so the credential is a **service account
token** with the **Editor** role (the role bounds what the write tools can do: no users, datasources or settings; for a read-only server use Viewer and add `--disable-write`). Grafana has
no volume, so what is saved through the MCP is lost at the next Grafana restart: dashboards that stay are ConfigMaps in Git, and the skill `grafana-dashboards` has Claude draft live and then commit them. The token is passed in the environment variable
`GRAFANA_SERVICE_ACCOUNT_TOKEN`, so it is not written to `~/.claude.json` on the PVC.

**Create** the token in Grafana (Administration, Users and access, Service accounts: role Editor, then Add service account token; an expiry is optional, since the pod holds no state and the Secret is replaced by editing the source Secret and restarting) and store it
as a SOPS-encrypted Secret `claude-grafana` with the key `GRAFANA_SERVICE_ACCOUNT_TOKEN` in `k8s/infra/secret-store/` (add it to that `kustomization.yaml`; "Secrets (SOPS)" in the root `readme.md`).
The ExternalSecret `claude-grafana` copies it into `claude-system` (hourly; it reports a sync error until the source exists, like `ghcr-pull`). The reader role
`reader-claude-system` may `get` only that name. Then restart the pod (`kubectl -n claude-system rollout restart deploy/claude-rc`): it registers the server only at start,
and Reloader is deliberately not set to watch this Secret, because a restart ends the session. After a rotation, restart again at a convenient time.
Egress: the Grafana pod on port 3000 only (`networkpolicy.yaml`, and `grafana-claude-mcp` in `k8s/infra/kube-prometheus-stack/networkpolicy.yaml` for the ingress side). Check with `claude mcp list` in the pod.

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

## kubectl for homelab-runners (read-only, through Omni)

The single-node cluster in `talos-runner-vm` (`k8s/clusters/homelab-runners/`) is reached through Omni's Kubernetes proxy with a static token that carries the group
`claude-read-only`. The cluster binds that group to `view` (no Secrets) and `claude-extra-view` in `k8s/clusters/homelab-runners/rbac.yaml`, which its own Flux applies. If the Secret
`claude-homelab-runners-kubeconfig` exists, it is mounted at `/etc/homelab-runners-kubeconfig/homelab-runners.kubeconfig`; use it with `kubectl --kubeconfig`. Egress: Omni's Kubernetes proxy name only.

Without `--groups` Omni gives such a token `system:masters`, which is cluster-admin on `homelab-runners`, so always pass it. **Create** the token on your machine, check it, and store it:

```sh
omnictl kubeconfig --service-account -c homelab-runners --user claude-rc --groups claude-read-only --ttl 8760h --force --merge=false homelab-runners.kubeconfig
kubectl --kubeconfig homelab-runners.kubeconfig auth can-i get secrets -A       # no
kubectl --kubeconfig homelab-runners.kubeconfig auth can-i '*' '*' -A           # no
kubectl --kubeconfig homelab-runners.kubeconfig get nodes                       # works
```

Put the file in `claude-homelab-runners-kubeconfig.enc.yaml` (SOPS, "Secrets (SOPS)" in the root `readme.md`) under the key `homelab-runners.kubeconfig`, add it to `kustomization.yaml`, delete the local copy, and check that its `server:`
host is the one the network policy allows. The token cannot be revoked on its own: Omni can only delete the signing key (`omnictl delete jwtpublickeys <kid>`), which invalidates every token signed in the same window,
so a leak means a new kubeconfig for each of them. It expires after 365 days (`prometheusrule.yaml` alerts 30 and 7 days before the date recorded there): renew by creating a new one the same way, replacing the Secret and updating that date in the same PR; Reloader is not set, the file updates in the running pod.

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

## Pages in other namespaces

`elevate-api`, `jobs-api`, `registry-config` and `zones-api` run in `cockpit-system`, the usage, Trivy, Volumes, Garage, Registry, Zones, Run jobs and Elevate pages in `cockpit-pages-system` (`../cockpit-system/`, [README](../cockpit-system/README.md); `../cockpit-pages-system/`); they are the pages the cockpit links to and have no internet access. Their tokens for `claude-rc` land in the Secret `claude-elevated-kubeconfigs` in `rbac.yaml` here.

The Update VMs page (`vm-upgrade/`), the share URLs page (`urlshare/`) and the cockpit (`cockpit/`) run in `agents-helpers-system` (`../agents-helpers/`, [README](../agents-helpers/README.md)): they reach the internet, so they are kept out of this namespace.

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
kubectl -n agents-helpers-system get pods -l app=cockpit
kubectl -n claude-system logs deploy/claude-rc -c usage-poller --tail=3                 # "polled" every 5 minutes
kubectl -n agents-helpers-system port-forward deploy/cockpit 8080:8080                # needs a human kubeconfig: agents-helpers-system is not opted in to an elevate tier
curl -s localhost:8080/api/v1/status | jq 'keys, .meta'                               # meta.workflow.failed names a source that did not answer
```
