# Run Flux without zot

Flux and the nodes pull through zot only (`docs/registry-mirrors.md`). Use this when a cluster has no zot yet (rebuilt from empty) or when zot cannot serve and Flux has to reach the upstream registries once.
Nothing in the repo allows the internet for Flux any more, so each step below is a temporary exception that you remove afterwards.

On a running cluster a zot outage only holds back new versions: source-controller keeps what it fetched and the nodes keep the images they have. Fix zot first; this runbook is for when that is not possible or there is no zot.

## What depends on zot

| What | Where | Without zot |
|---|---|---|
| The manifests artifact, the charts and the Flux distribution | `ZOT_MIRROR_GHCR`, `ZOT_MIRROR_QUAY`, `ZOT_MIRROR_K8S` in `k8s/clusters/homelab/cluster-vars.env`; the FluxInstance `sync.url` and `distribution.artifact` take the registry from `ZOT_MIRROR_GHCR` at build time | Set the variables to the upstream registries |
| Egress of the Flux pods | `flux-system-egress-zot` and `flux-system-egress-zot-operator` allow zot only | A temporary policy (below) |
| Image pulls on the nodes | `patches/shared/zot-mirrors.yaml` (`skipFallback: true`) and `patches/shared/image-verification.yaml` (cosign key of the mirror-signer), both applied in Omni by hand | Remove both patches in Omni |
| Trust bundle injection | `TRUST_INJECT` in `cluster-vars.env` | Leave it off until trust-manager has synced the Bundles |

## Cilium audit mode is not the tool for this

`policyAuditMode` (Helm value of `k8s/infra/cilium/helm-release.yaml`, or `policy-audit-mode` in the `cilium-config` ConfigMap) makes Cilium [allow all traffic and only log what it would drop](https://github.com/cilium/cilium/blob/main/Documentation/security/policy-creation.rst), for every endpoint of the cluster, layers 3 and 4 only. Turning it on lifts every other policy too, including the default denies of core and the zones. A per-endpoint setting (`cilium-dbg endpoint config <id> PolicyAuditMode=Enabled`, needs `exec` in the Cilium pod) is narrower but resets when the Cilium pod restarts or the pod is recreated. Use the policy below instead.

## Temporary egress for the Flux pods

Apply it by hand (the owner's kubeconfig): Flux cannot deliver it, because it is what Flux needs to fetch anything. Delete it when you are done; Flux does not prune it because it is not in Git.

```yaml
apiVersion: cilium.io/v2
kind: CiliumNetworkPolicy
metadata:
  name: flux-system-egress-upstream-temporary
  namespace: flux-system
spec:
  endpointSelector:
    matchExpressions:
      - key: app.kubernetes.io/name
        operator: In
        values:
          - flux-operator
  egress:
    - toEndpoints:
        - matchLabels:
            k8s:io.kubernetes.pod.namespace: kube-system
            k8s:k8s-app: kube-dns
      toPorts:
        - ports:
            - port: "53"
              protocol: ANY
          rules:
            dns:
              - matchPattern: "*"
    - toFQDNs:
        - matchName: github.com
        - matchName: api.github.com
        - matchPattern: "*.githubusercontent.com"
        - matchName: ghcr.io
        - matchName: quay.io
        - matchPattern: "cdn*.quay.io"
        - matchName: registry.k8s.io
        - matchPattern: "*.pkg.dev"
      toPorts:
        - ports:
            - port: "443"
              protocol: TCP
---
apiVersion: cilium.io/v2
kind: CiliumNetworkPolicy
metadata:
  name: flux-system-egress-upstream-temporary-controllers
  namespace: flux-system
spec:
  endpointSelector:
    matchExpressions:
      - key: app
        operator: In
        values:
          - source-controller
          - kustomize-controller
  egress:
    - toEndpoints:
        - matchLabels:
            k8s:io.kubernetes.pod.namespace: kube-system
            k8s:k8s-app: kube-dns
      toPorts:
        - ports:
            - port: "53"
              protocol: ANY
          rules:
            dns:
              - matchPattern: "*"
    - toFQDNs:
        - matchName: github.com
        - matchPattern: "*.githubusercontent.com"
        - matchName: ghcr.io
        - matchName: quay.io
        - matchPattern: "cdn*.quay.io"
        - matchName: registry.k8s.io
        - matchPattern: "*.pkg.dev"
      toPorts:
        - ports:
            - port: "443"
              protocol: TCP
```

The hosts are those of the old rules plus `registry.k8s.io` and `*.pkg.dev` for charts the variables map to those registries; remove what the first sync does not need. If a source stays not ready, find the missing host in the drop metrics (skill `cilium-drops`).

## A cluster with no zot (rebuild)

1. In a pull request, set `ZOT_MIRROR_GHCR=ghcr.io`, `ZOT_MIRROR_QUAY=quay.io` and `ZOT_MIRROR_K8S=registry.k8s.io` in `cluster-vars.env` and comment out `TRUST_INJECT`. `ZOT_MIRROR_GHCR` must stay defined: the FluxInstance build fails without it. Merge it and wait for `publish-manifests.yaml`, because the artifact on ghcr.io is what the new cluster reads.
2. Do not apply `zot-mirrors.yaml` and `image-verification.yaml` in Omni yet: nodes then pull from upstream.
3. Follow "Bootstrap" in the root `readme.md` (Cilium, Flux Operator, `sops-age`, `flux-instance.yaml`).
4. When the `flux-system` namespace exists, apply the temporary policies above. With `policyEnforcementMode: always` a pod that no policy allows has no egress at all, so the Flux pods cannot fetch anything until they are applied. I have not checked how the first Cilium takeover by Flux orders against the `flux-system` policies.
5. Wait for `gitops-infra-registry-system` to be Ready (`kubectl get kustomization -n flux-system`).
6. zot is empty: run `mirror-images.yaml` and `mirror-helmcharts.yaml` with `force` on (needs the `arc-mirror` runners), then check the copies are signed (`zot_image_untrusted`, skill `zot-mirror-check`).
7. Restore, in this order: a pull request that puts the zot values back in `cluster-vars.env`; wait for Flux to apply it and for the OCIRepositories to be Ready from zot; `kubectl delete ciliumnetworkpolicy -n flux-system flux-system-egress-upstream-temporary flux-system-egress-upstream-temporary-controllers`; apply the two Talos patches in Omni (one machine first), restart Spegel (`docs/registry-mirrors.md`, "After changing a Talos registry patch"); set `TRUST_INJECT=true` once the Bundles have synced.

## zot cannot serve on a running cluster

Prefer fixing zot (`kubectl -n registry-system get pods`; its data is in Garage). If a change has to reach the cluster while zot is down, Git cannot deliver it: the artifact is read from zot. Steps 1 and 4 apply (the pull request puts the upstream values in `cluster-vars.env`), but the FluxInstance `sync.url` of the running cluster also names zot, so you have to set it back by hand (`kubectl edit fluxinstance flux -n flux-system`, `spec.sync.url`), and the nodes need the Omni patches removed as in step 2. This path has not been tried; the restore is step 7.

## What this runbook does not cover

- Restoring zot's content: `docs/registry-mirrors.md`, "Copies pushed by CI".
- The signing keys of the mirror-signer and the verification rules: `k8s/infra/mirror-signer-system/mirror-signer/README.md`.
