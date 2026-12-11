# dependency-track-system

- `dependency-track/`: Dependency-Track 5 with a single-instance CNPG PostgreSQL (`dependency-track-db`, `k8s/infra/post-workloads/dependency-track-system/`).
- `../dependency-track-jobs-system/`: the config, retire and VEX-export CronJobs and the secrets they hold (zone `egress`, see below).
- `sbom-hook/`: receives the trivy operator's webhook in `trivy-system` and uploads every SBOM to Dependency-Track, which queries `trivy-service.trivy-system:4954`.
  One project per image in a namespace and one version per tag, see "Projects" below.

## Zones

The namespace is zone `edge`: the internet reaches the UI (Cloudflare tunnel, Traefik) and the api-server fetches vulnerability feeds and package metadata from the internet. It holds no GitHub token and no Kubernetes write access.
The jobs that do (`dependency-track-config`, `dependency-track-retire`, `dependency-track-vex-export`) run in `dependency-track-jobs-system` (zone `egress`, `../dependency-track-jobs-system/`) and call the api-server over the cluster network. The config Job writes the API key of the `sbom-uploader` team into this namespace through a Role.
The VulnCheck token (SOPS) stays here, because Dependency-Track stores it in its database; an External Secrets store in `clustersecretstore.yaml` lets the jobs namespace copy it.

## Network policies

`networkpolicy.yaml` denies all traffic in both directions for the namespace and then allows, per workload, what Hubble showed
it needs. Dependency-Track may reach Postgres (5432), `trivy-service` in `trivy-system` (4954) and the vulnerability feeds;
`sbom-hook` takes the webhook of the trivy operator (4195) and reaches `dependency-track-api-server` (8080), which also accepts Traefik, the pods of `dependency-track-jobs-system`, `claude-rc` and the cockpit Trivy page.
The jobs' own policies are in `../dependency-track-jobs-system/networkpolicy.yaml`.

## Projects: one project per image in a namespace, one version per tag

`sbom-hook` names a project `namespace/repository` (for example `claude-system/casperthygesen/talos-gitops/claude-runner`, from the `SbomReport`)
and its version is the image tag (`v3.8.0`; the digest if there is no tag). A tag that moves to a new digest updates its version in place.

A tag seen for the first time starts as a clone of the newest version of the project (`POST /api/v2/projects/{uuid}/clone` with components, findings,
audit history, policy violations, properties and tags; the clone also becomes the latest version), and the BOM is then uploaded to it. The audit decisions
come along for components that stay the same, and a decision on a component whose version changed is a different finding, which the docs do not say more about
([project versions](https://dependencytrack.github.io/docs/next/guides/user/managing-project-versions/),
[findings](https://dependencytrack.github.io/docs/next/concepts/vulnerability-findings/)). If the clone fails, the upload still creates an empty version.
The registry host is not in the name (the retire job reads it from a table without it), so the same repository on two registries in one namespace shares a project.
Workloads of one namespace that run the same image share the project; with different tags they are different versions.

A version that is no longer running would stay active forever, so `../dependency-track-jobs-system/retire/retire-cronjob.yaml` (daily) marks it inactive when no
`SbomReport` has its namespace, repository and tag and it has had no upload for 2 days (it only touches projects tagged `kubernetes`, and retires nothing when the report list is short).
Dependency-Track retention (`maintenance/projects.retention.type=AGE`, `projects.retention.days=30`, set in `config-configmap.yaml`) then deletes inactive versions
after 30 days, with their decisions. A version that returns is activated again by its next upload (`isActive: true`). The key of the job is the team `project-retirer`;
the team `sbom-uploader` also needs `VIEW_PORTFOLIO` and `PORTFOLIO_MANAGEMENT_CREATE` for the clone.
The job fails until the config CronJob has created its key, and there is no dry run.

Earlier layouts (`registry/repo` with digests, `namespace/workload/container` and `namespace/repository` with `current`) are not migrated: they stop receiving uploads and the same job retires them.

## Assessing findings from the claude-rc pod

The `claude-triage` team (view portfolio and vulnerabilities, read/create/update analysis; no BOM upload, no admin) has its
key in the Secret `dependency-track-claude-api-key` of `claude-system`, created once by `config-cronjob.yaml` (jobs) and exposed to
the pod as `DT_API_KEY` (with `DT_URL`). A session records its assessment with `PUT /api/v1/analysis` (state, justification,
response, comment); the daily VEX export then turns *not affected* decisions into a pull request. The key is never printed. The `cockpit-reader` team (view portfolio and vulnerabilities only) has its key in `dependency-track-cockpit-api-key` of `cockpit-system`, for the priority panel of the Trivy page.
Sessions assess only findings that are not applicable to an image, as `NOT_AFFECTED` / `FALSE_POSITIVE` (also when a bump would fix them); they reach the VEX export. Applicable findings are left open, with or without a fix. CVEs that do not apply to any image go in `trivy-system/trivy-operator/ignore/trivyignore.yaml` instead, never assessed by hand: `trivy-system/vuln-policy-bundle/` turns that file into Dependency-Track vulnerability policies. See the `dependency-track` skill.

## The Dependency-Track KEK

The chart does not generate the key encryption key. External Secrets generates it once in the cluster store
(`k8s/infra/secret-store/`, never overwritten) and `dependency-track/external-secret-kek.yaml` copies the Secret
`dependency-track-kek` (key `kek`, 32 random characters, base64) here. The key is therefore
not in Git: if the Secret is lost, everything Dependency-Track stored encrypted in its database becomes unreadable. Back it
up (`kubectl -n dependency-track-system get secret dependency-track-kek`, needs Secret read access) if that matters.
Until the ExternalSecret has synced, the api-server pods wait in `CreateContainerConfigError` and then start on their own.

## Access

The UI is at `https://dtrack.portableinfo.cloud`: Cloudflare (with an Access policy) -> tunnel -> Traefik
(`post-workloads/ingress-system/ingressroute.yaml`: `/api` to the api-server, the rest to the frontend). The browser
calls the API on the same origin, so there is no CORS and no second hostname. In the tunnel's **Public hostname** tab add
`dtrack.portableinfo.cloud` with service `HTTP` `traefik.ingress-system.svc:80`, and put a Cloudflare Access policy on it in Zero Trust.

There is no LAN address: clients in the cluster use `dependency-track-api-server.dependency-track-system.svc:8080` and everyone else uses the hostname above.

## KEV: turning bare CVEs into "is this exploited?"

Trivy itself has no KEV data, and trivy-operator reports (and its metrics) only carry severity/CVSS. KEV enrichment
comes from Dependency-Track 5, which has two relevant pieces. Both are stored in its database, so Helm values cannot set
them; `../dependency-track-jobs-system/config/config-cronjob.yaml` (a CronJob every hour, and Reloader runs it when its ConfigMap changes) applies them through the REST API:

1. **KEV data sources**: CISA KEV and ENISA KEV are enabled. Dependency-Track then flags findings whose CVE (or alias) is
   known exploited, with the required action and a known-ransomware flag. It needs egress to `www.cisa.gov` and
   `raw.githubusercontent.com`. VulnCheck KEV is enabled too: its token is the SOPS Secret `dependency-track-vulncheck` (`vulncheck-token.enc.yaml`, key `api-token`), which the config Job copies into the Dependency-Track secret store as `VULNCHECK_API_TOKEN` (extension configs refer to secrets by name) and needs egress to `api.vulncheck.com` and `serve.vulncheck.com` (the backup download is redirected there).
2. **Trivy vulnerability analyzer**: enabled with API URL `http://trivy-service.trivy-system.svc.cluster.local:4954`.
   It reuses the trivy server that trivy-operator runs, so the zot-mirrored database is used and the analyzer needs no
   internet access. The server has no token set. It scans libraries and OS packages (`scanOs`), so Debian and Alpine findings show up too.

The settings live in the ConfigMap `dependency-track-config` (`extensions.json`: extension point, extension name, config)
and are merged over the current settings; add entries there for other analyzers or data sources. Notifications, policies and
the NVD/GitHub/OSV sources are not managed (UI only, defaults kept).

The same Job bootstraps access, from desired state kept as data in the ConfigMap `dependency-track-config`
(`teams.json`, `properties.json`, `extensions.json`). The script is a generic loop over those files, so a change is an edit
of the JSON. `properties.json` lists config properties as strings (group, name, value); only declared ones are managed and
an unknown one fails the Job. The telemetry default is set with `DT_TELEMETRY_SUBMISSION_DEFAULT_ENABLED` in the HelmRelease;
it only seeds a fresh install. Dependency-Track has no declarative provisioning of the admin, teams or API keys
([upstream issue 6193](https://github.com/DependencyTrack/dependency-track/issues/6193)), hence the Job.

External Secrets generates the admin password once (`k8s/infra/secret-store/`) and `../dependency-track-jobs-system/config/external-secret-admin.yaml` copies it into
`dependency-track-admin` of `dependency-track-jobs-system`, so it exists before the Job first runs. On the first run `config-cronjob.yaml` (jobs) changes the built-in
`admin/admin` to it, creates the teams, stores their API keys and applies the settings above. To use your own password, change
the key `password` in the Secret `dependency-track-admin` of the namespace `secret-store-system`. An existing installation just logs in
with the Secret; the password is never reset. If the password was already changed by hand, the Job fails with a clear message:
put the current admin password in the `secret-store-system` Secret.

| Secret | Keys | Created by | Used by |
|---|---|---|---|
| `dependency-track-kek` | `kek` | `external-secret-kek.yaml` (generated in `secret-store-system`) | api-server |
| `dependency-track-admin` | `username`, `password` | `external-secret-admin.yaml` (jobs; generated in `secret-store-system`) | `config-cronjob.yaml` (jobs) |
| `dependency-track-api-key` | `api-key` (team `sbom-uploader`) | `config-cronjob.yaml` (jobs) | `sbom-hook` |
| `dependency-track-vex-api-key` | `api-key` (team `vex-exporter`) | `config-cronjob.yaml` (jobs) | `vex-export-cronjob.yaml` (jobs) |
| `dependency-track-retire-api-key` | `api-key` (team `project-retirer`) | `config-cronjob.yaml` (jobs) | `retire-cronjob.yaml` (jobs) |
| `dependency-track-vulncheck` | `api-token` | `vulncheck-token.enc.yaml` (SOPS, in this namespace; the jobs namespace copies it) | `config-cronjob.yaml` (jobs) |
| `dependency-track-vex-github` | `token` | `external-secret-vex-github.yaml` (jobs; copied from `github-tokens-system`, where it is minted) | `vex-export-cronjob.yaml` (jobs) |

Teams keep their permissions (`sbom-uploader`: `BOM_UPLOAD`, `PROJECT_CREATION_UPLOAD`, `VIEW_PORTFOLIO`, `PORTFOLIO_MANAGEMENT_CREATE`; `vex-exporter`: `VIEW_PORTFOLIO`,
`VULNERABILITY_ANALYSIS_READ`; `project-retirer`: `VIEW_PORTFOLIO`, `PORTFOLIO_MANAGEMENT_UPDATE`); permissions are only added. A key is created only when its Secret does not exist, and is never
printed or overwritten. While the key Secret is missing, `sbom-hook` logs `DRY RUN: would upload ...` and the VEX export
prints that it has nothing to export.

**Key rotation / recovery.** Delete the key Secret; the next run (within an hour, or run it from the Elevate page) creates a new key and Secret. The old
key stays valid: revoke it in the UI (Administration, Access Management, Teams, the team's API keys). Reloader restarts the
consumers that read the key at start (`sbom-hook`, the claude-rc pod); the VEX export reads it
on each run. If the Job created a key but failed to store the Secret, the next run creates another; revoke the unused one.
A lost admin Secret is recovered by seeding it with the current admin password.

## Exporting Dependency-Track decisions to the VEX repository

Enabled (daily). Check its first pull request before merging it. Statements are per image repository, not per digest: the product is the project PURL without version and arch (`pkg:oci/<name>?repository_url=<registry>/<repo>`), so a decision covers every tag and digest of that repository. Only the latest deployed version of each project is exported (the version marked latest, else the newest upload): older tags are ignored, so their digests are not scanned. A *not affected* or *false positive* statement names the package without version and qualifiers, so it keeps holding when the image moves to a new package version; a *resolved* (fixed) statement keeps the version. The exporter reads all project pages (100 per page).

`../dependency-track-jobs-system/vex-export/vex-export-cronjob.yaml` is a daily CronJob that turns the analysis decisions made in Dependency-Track (state
*not affected*, *false positive* or *resolved* on a finding) into OpenVEX documents in `vex/pkg/oci/<registry>/<repository>/`
of this repository, regenerates `vex/index.json` and opens a pull request from the branch `dependency-track/vex-export`.
Merge it and the `vex-cache` image is rebuilt from `vex/`; the next scan job hides those findings. The exporter only changes
files under `vex/`, never pushes to `main`, and rebuilds all of `vex/pkg/oci/` from the current Dependency-Track decisions
on every run. Any existing OCI documents not produced from those decisions are removed, regardless of author; Dependency-Track
is the only path for adding OCI assessments. Findings on components without a PURL are skipped.

It pushes as a GitHub App, so no long-lived token is stored: each run signs a JWT with the App's private key and trades it for a
one-hour installation token that the request narrows to this repository with Contents and Pull requests read/write.
Without the Secret the Job is a dry run that prints the documents it would write.

1. Create a separate App (not the one of `claude-system`, which also has Workflows): GitHub, Settings > Developer settings >
   GitHub Apps > New. Repository permissions **Contents** and **Pull requests**: read and write; **Metadata**: read; everything
   else off. Untick "Webhook active". Never make it a bypass actor in a ruleset.
2. Generate a private key (`.pem`), install the App only on `talos-gitops`, and note the **App ID** and the **installation ID**
   (the number at the end of the installation's URL, `https://github.com/settings/installations/<id>`).
3. The Secret `dependency-track-vex-github-app` in `github-tokens-system`, with the keys `app-id`, `installation-id` and
   `private-key.pem`, is the SOPS-encrypted `k8s/infra/github-tokens-system/vex-github-app.enc.yaml` (same procedure as `claude-github-app`,
   "Secrets (SOPS)" in the root `readme.md`). External Secrets turns it there into the one-hour token and
   `dependency-track-system` copies the token (`kubectl -n dependency-track-system get externalsecret dependency-track-vex-github`).
4. Run it once instead of waiting for the schedule:
   `kubectl -n dependency-track-system create job --from=cronjob/dependency-track-vex-export vex-first` and read its logs.

The API key comes from `config-cronjob.yaml` (jobs) (team `vex-exporter`). Trivy identifies a scanned image by the PURL
`pkg:oci/<name>@<digest>?repository_url=<registry>/<repository>`. The export writes the product without the version, so one decision covers
every tag and digest of the repository. Trivy (0.77.0) looks the document up in `index.json` by the scanned PURL without version and arch but with
`repository_url`, then go-vex `PurlMatches` lets a statement product without a version match any version, so a pod that moves to a new tag or
digest keeps its decisions. Not tested end to end: the first merged export has to show a finding hidden in a scan.

Findings come from the projects/SBOMs uploaded to Dependency-Track. `sbom-hook/` (Redpanda Connect) receives every
`SbomReport` that trivy-operator produces or regenerates through its webhook (`operator.webhookBroadcastURL`) and uploads
it, one project per image; reports are regenerated after `scannerReportTTL`, so nothing needs a second upload path. It
uses the API key created by `config-cronjob.yaml` (jobs).
