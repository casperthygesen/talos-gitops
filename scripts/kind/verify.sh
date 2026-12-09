#!/usr/bin/env bash
# Wait for what up.sh started and check it, the same way locally and in the e2e workflow (docs/kind.md).
# See lib.sh for KIND_KUBECONFIG.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
# shellcheck source=scripts/kind/lib.sh
. scripts/kind/lib.sh

wait="${WAIT:-10m}"
# shellcheck disable=SC2016 # yq syntax
BLOCKED_BY_SUSPENDED='[.items[] | select(.spec.suspend == true) | .metadata.name] as $s
  | .items[] | select(.spec.suspend != true) | .metadata.name as $n
  | .spec.dependsOn[]? | select(.name as $d | $s | contains([$d])) | $n + " depends on the suspended " + .name'

echo "::: the flux-system Kustomization applies the cluster directory (the other Kustomizations)"
kubectl wait --for=condition=Ready kustomization/flux-system -n flux-system --timeout="${wait}"
kubectl get ocirepository flux-system -n flux-system -o jsonpath='Flux synced {.status.artifact.revision}{"\n"}'
if [ "${E2E_CI:-}" = true ]; then
  url="$(kubectl get ocirepository flux-system -n flux-system -o jsonpath='{.spec.url}')"
  case "${url}" in
    oci://zot.registry-system.svc.cluster.local:5000/*) echo "the artifact came through zot: ${url}" ;;
    *) echo "::error::the manifests artifact is not read from zot: ${url}" >&2; exit 1 ;;
  esac
fi

echo "::: no Kustomization depends on a suspended one (it would never be Ready)"
blocked="$(kubectl get kustomization -n flux-system -o yaml | yq "${BLOCKED_BY_SUSPENDED}")"
if [ -n "${blocked}" ]; then
  echo "::error::${blocked}" >&2
  exit 1
fi

echo "::: Kustomizations (the foundation first, so a break there fails early)"
foundation=(gitops-infra-bootstrap gitops-infra-controllers gitops-infra-cert-issuers gitops-infra-cilium gitops-infra-coredns)
{
  printf '%s\n' "${foundation[@]}"
  kubectl get kustomization -n flux-system -o yaml |
    yq '.items[] | select(.spec.suspend != true) | .metadata.name' |
    grep -vxF "$(printf '%s\n' "${foundation[@]}")"
} |
  while read -r name; do
    kubectl wait --for=condition=Ready "kustomization/${name}" -n flux-system --timeout="${wait}"
  done

echo "::: HelmReleases that are not suspended"
kubectl get helmrelease -A -o yaml |
  yq '.items[] | select(.spec.suspend != true) | .metadata.namespace + " " + .metadata.name' |
  while read -r namespace name; do
    kubectl wait --for=condition=Ready "helmrelease/${name}" -n "${namespace}" --timeout="${wait}"
  done

echo "::: Flux took Cilium and CoreDNS over from the bootstrap install and kubeadm"
helm -n kube-system history cilium
kubectl -n kube-system get ds cilium -o jsonpath='cilium: managed-by {.metadata.labels.app\.kubernetes\.io/managed-by}{"\n"}'
kubectl -n kube-system get deploy coredns -o jsonpath='coredns: managed-by {.metadata.labels.app\.kubernetes\.io/managed-by}, {.spec.template.spec.containers[0].image}{"\n"}'
[ "$(kubectl -n kube-system get deploy coredns -o jsonpath='{.metadata.labels.app\.kubernetes\.io/managed-by}')" = Helm ]
[ "$(kubectl -n kube-system get ds cilium -o jsonpath='{.metadata.labels.app\.kubernetes\.io/managed-by}')" = Helm ]
[ "$(helm -n kube-system history cilium -o json | yq 'length')" -ge 2 ]

echo "::: apps: the API server dry-run (the apps tier is suspended: no Kyverno and no SOPS key here)"
# renovate needs CRDs from app-controllers, which is suspended
kustomize_build() { if command -v kustomize >/dev/null; then kustomize build "$@"; else kubectl kustomize "$@"; fi; }
apps="$(mktemp)"
trap 'rm -f "${apps}"' EXIT
for app in adguard arc-runner claude-system fileserver gha-cache harper-pad; do
  kustomize_build "k8s/apps/${app}" --load-restrictor=LoadRestrictionsNone
  echo "---"
done >"${apps}"
yq 'select(.kind == "Namespace")' "${apps}" | kubectl apply -f -
yq 'select(has("sops") | not)' "${apps}" | kubectl apply --dry-run=server -f -

echo "::: kind cluster verified"
