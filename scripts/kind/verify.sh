#!/usr/bin/env bash
# Wait for what up.sh started and check it, the same way locally and in the e2e workflow (docs/kind.md).
# Usage: verify.sh [stage...]   (default: every stage, in order; the e2e workflow runs one step per stage)
#   sync            the flux-system Kustomization applied the cluster directory
#   suspended       no Kustomization depends on a suspended one
#   kustomizations  every Kustomization that is not suspended is Ready
#   helmreleases    every HelmRelease that is not suspended is Ready
#   takeover        Flux took Cilium and CoreDNS over from the bootstrap install and kubeadm
#   apps            the API server dry-run of the apps tier
# See lib.sh for KIND_KUBECONFIG. WAIT sets the timeout of one wait (default 10m).
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
# shellcheck source=scripts/kind/lib.sh
. scripts/kind/lib.sh

wait="${WAIT:-10m}"
# shellcheck disable=SC2016 # yq syntax
BLOCKED_BY_SUSPENDED='[.items[] | select(.spec.suspend == true) | .metadata.name] as $s
  | .items[] | select(.spec.suspend != true) | .metadata.name as $n
  | .spec.dependsOn[]? | select(.name as $d | $s | contains([$d])) | $n + " depends on the suspended " + .name'

stage_sync() {
  kubectl wait --for=condition=Ready kustomization/flux-system -n flux-system --timeout="${wait}"
  kubectl get ocirepository flux-system -n flux-system -o jsonpath='Flux synced {.status.artifact.revision}{"\n"}'
}

# a Kustomization that depends on a suspended one would never be Ready
stage_suspended() {
  local blocked
  blocked="$(kubectl get kustomization -n flux-system -o yaml | yq "${BLOCKED_BY_SUSPENDED}")"
  if [ -n "${blocked}" ]; then
    echo "::error::${blocked}" >&2
    return 1
  fi
}

# the foundation first, so a break there fails early
stage_kustomizations() {
  local foundation=(gitops-infra-bootstrap gitops-infra-controllers gitops-infra-cert-issuers gitops-infra-cilium gitops-infra-coredns)
  local name
  {
    printf '%s\n' "${foundation[@]}"
    kubectl get kustomization -n flux-system -o yaml |
      yq '.items[] | select(.spec.suspend != true) | .metadata.name' |
      grep -vxF "$(printf '%s\n' "${foundation[@]}")"
  } |
    while read -r name; do
      kubectl wait --for=condition=Ready "kustomization/${name}" -n flux-system --timeout="${wait}"
    done
}

stage_helmreleases() {
  local namespace name
  kubectl get helmrelease -A -o yaml |
    yq '.items[] | select(.spec.suspend != true) | .metadata.namespace + " " + .metadata.name' |
    while read -r namespace name; do
      kubectl wait --for=condition=Ready "helmrelease/${name}" -n "${namespace}" --timeout="${wait}"
    done
}

stage_takeover() {
  helm -n kube-system history cilium
  kubectl -n kube-system get ds cilium -o jsonpath='cilium: managed-by {.metadata.labels.app\.kubernetes\.io/managed-by}{"\n"}'
  kubectl -n kube-system get deploy coredns -o jsonpath='coredns: managed-by {.metadata.labels.app\.kubernetes\.io/managed-by}, {.spec.template.spec.containers[0].image}{"\n"}'
  [ "$(kubectl -n kube-system get deploy coredns -o jsonpath='{.metadata.labels.app\.kubernetes\.io/managed-by}')" = Helm ]
  [ "$(kubectl -n kube-system get ds cilium -o jsonpath='{.metadata.labels.app\.kubernetes\.io/managed-by}')" = Helm ]
  [ "$(helm -n kube-system history cilium -o json | yq 'length')" -ge 2 ]
}

# the apps tier is suspended (no Kyverno and no SOPS key here), so its manifests are only dry-run against the API server
stage_apps() {
  local app
  kustomize_build() { if command -v kustomize >/dev/null; then kustomize build "$@"; else kubectl kustomize "$@"; fi; }
  apps="$(mktemp)"
  trap 'rm -f "${apps}"' EXIT
  # renovate needs CRDs from app-controllers, which is suspended
  for app in adguard agents-helpers arc-runner claude-system cockpit-pages-system cockpit-system fileserver fileserver-admin-ui-system gha-cache harper-pad; do
    kustomize_build "k8s/apps/${app}" --load-restrictor=LoadRestrictionsNone
    echo "---"
  done >"${apps}"
  yq 'select(.kind == "Namespace")' "${apps}" | kubectl apply -f -
  # ClusterSPIFFEID: its CRD comes from the spire-crds release, which is suspended in kind
  yq 'select((has("sops") | not) and .kind != "ClusterSPIFFEID")' "${apps}" | kubectl apply --dry-run=server -f -
}

stages=("$@")
if [ "${#stages[@]}" -eq 0 ]; then
  stages=(sync suspended kustomizations helmreleases takeover apps)
fi
for stage in "${stages[@]}"; do
  if ! declare -F "stage_${stage}" >/dev/null; then
    echo "unknown stage '${stage}'; see the head of $0" >&2
    exit 2
  fi
  echo "::: ${stage}"
  "stage_${stage}"
done
echo "::: verified: ${stages[*]}"
