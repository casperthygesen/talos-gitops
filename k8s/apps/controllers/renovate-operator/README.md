# Renovate's host side

Renovate (operator and jobs) runs in the isolated cluster `homelab-runners` (`k8s/clusters/mirror-runner-a/README.md`, "Renovate").
`renovate-system` here keeps what it uses from the host:

| Part | What |
|---|---|
| `job-cache/` | `ValkeyCluster/renovate-job-cache`, the package lookup cache, behind `renovate-job-cache-lb` (192.168.1.249) with the certificate name `renovate-job-cache.renovate-system.svc`; ACL user `renovate-isolated` |
| `external-secrets.yaml` | the password of `renovate-isolated`, from the cluster store (the same value is pushed into the isolated cluster) |
| `github-app-credentials.enc.yaml` | the Renovate GitHub App (`APP_ID`, `INSTALL_ID`, `PEM`; label `renovate-operator.mogenius.com/allow-ref: "true"`), SOPS on the host because a GitHub App key cannot be generated; pushed into the isolated cluster |
| `networkpolicy.yaml` | the cache admits the Valkey operator and the isolated cluster's VM |

The Valkey operator (`k8s/infra/controllers/valkey-operator-system/`) watches this namespace. The repository cache is the Garage bucket
`renovate-isolated` (`k8s/apps/garage-system/`), the alerts are `k8s/infra/kube-prometheus-stack/prometheusrule-renovate.yaml`.
