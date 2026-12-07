# Renovate in the cluster

[renovate-operator](https://github.com/mogenius/renovate-operator) runs Renovate for the `casperthygesen` repositories from
the namespace `renovate-system`, with a shared Valkey cache and a bucket on the shared Garage for Renovate's repository cache.
The GitHub Actions workflow (`.github/workflows/renovate.yaml`) runs daily as a fallback.

| Part | Where |
|---|---|
| Namespace, Renovate operator and CRDs, Valkey cluster, network policies and ExternalSecrets | here (`app-controllers`, so the CRDs exist first) |
| Valkey operator and CRDs (namespace `valkey-operator-system`, watching `renovate-system` and `registry-system`) | `k8s/infra/controllers/valkey-operator-system/` (infra tier, `gitops-infra-controllers`; it also runs the zot cache in `registry-system`) |
| Garage (bucket `renovate` on the shared three-node Garage) | `k8s/apps/garage-system/` |
| The `RenovateJob` | `k8s/apps/renovate/renovatejob.yaml` |

`k8s/apps/renovate/` has its own Flux Kustomization, `renovate` (`k8s/clusters/homelab/renovate.yaml`, after `app-controllers`), so
the `RenovateJob` waiting for the CRDs on the first reconcile does not hold back `app`.

## Secrets

Only one Secret is created by hand, in SOPS (`k8s/apps/renovate/github-app-credentials.enc.yaml`). Namespace
`renovate-system`, with the label `renovate-operator.mogenius.com/allow-ref: "true"`:

| Key | Value |
|---|---|
| `APP_ID` | the GitHub App's id |
| `INSTALL_ID` | the installation id on the `casperthygesen` repositories |
| `PEM` | the App's private key |

External Secrets creates the rest once and never overwrites it (generated in the cluster store, `k8s/infra/secret-store/`, copied by
`external-secrets.yaml`): `renovate-s3-key` (`access-key-id`, `secret-access-key`, the key of the `renovate` bucket in the shared Garage, used by the operator and the job pods).
External Secrets generates `renovate-valkey-credentials` for the `renovate` Valkey ACL user. The Renovate controller
validates the Valkey server certificate against the cluster CA. Jobs use the package lookup cache in `job-cache/` (`ValkeyCluster/renovate-job-cache`,
one pod with its own password, `renovate-job-cache-credentials`) and the shared repository cache in Garage. Private packages on ghcr.io need a token in `hostRules` in the `RenovateJob` global config.

## Operating notes

- Flux installs the Valkey operator (`valkey-operator-system`) before creating `ValkeyCluster/renovate`. The Renovate HelmRelease starts once the
  `valkey-resources` release is installed, without waiting for the cluster to report Ready, and connects to `valkey-renovate`
  in cluster mode.
- The cluster needs three eligible Talos hosts for the intended placement. Each of its three shards has a replica on a
  different host. Initial primaries are spread across the hosts. Check the placement and live roles again after failover.
- Valkey uses ephemeral storage for cache, logs, and sessions.
- Renovate waits forever for a Valkey it cannot reach, so the global config of the `RenovateJob` probes the job cache first
  and leaves it out of the run when it does not answer. A restart of the pod only empties the cache.
- The UI is exposed through the Omni service exposer (`Service/renovate-operator-ui`, port 50095, Omni login, LAN only).
- Every repository in `discoveryFilters` loads its `renovate.json5` as repo config here, so a global-only option in one
  (`allowedCommands`, `platform`, `hostRules`, ...) is an error: those live in the inline global config of the `RenovateJob` and,
  for the Actions fallback, in each repository's `.github/workflows/renovate-config.js`. Keep the two in step.

## GitHub Actions fallback

Set `spec.suspend: true` on the `RenovateJob` and increase the frequency of the GitHub Actions workflow as needed.
