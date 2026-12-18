#!/usr/bin/env bash
# Create the kind cluster of docs/kind.md and let Flux bring the homelab cluster up in it. The e2e workflow runs this too, with the
# parts of the ARC runner in scripts/ci/e2e/hooks.sh (E2E_CI=true). Afterwards: scripts/kind/verify.sh.
#   OVERLAY    k8s/clusters/<overlay> to sync (default kind)
# See lib.sh for KIND_RUNTIME, KIND_NAME and KIND_KUBECONFIG.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
# shellcheck source=scripts/kind/lib.sh
. scripts/kind/lib.sh
# shellcheck source=scripts/kind/versions.env
. scripts/kind/versions.env

OVERLAY="${OVERLAY:-kind}"
KIND_VARS=() # KEY=value entries of the kind-vars ConfigMap, the values that only exist at run time

# Defaults for a laptop; scripts/ci/e2e/hooks.sh replaces them on the ARC runner.
prepare_kind_config() { cp scripts/kind/kind.yaml "$1"; }

create_cluster() {
  kindctl create cluster --name "${KIND_NAME}" --config "$1" --kubeconfig "${KUBECONFIG}" --wait 0s
  # rootful podman wrote it as root
  sudo chown "$(id -u):$(id -g)" "${KUBECONFIG}" 2>/dev/null || true
}

after_create() { :; }

api_host() { container inspect -f '{{(index .NetworkSettings.Networks "kind").IPAddress}}' "${KIND_NODE}"; }

before_flux() { :; }

# The registry that holds the manifests artifact: a registry container next to the node (REGISTRY_VERSION in versions.env). The host pushes to localhost:5000; the
# cluster pulls from registry_addr (an address of a private range, which Flux reads over plain HTTP).
registry_image() { echo "${REGISTRY_IMAGE:-mirror.gcr.io/library/registry:${REGISTRY_VERSION}}"; }
registry_run_args() { echo "--network kind -p 5000:5000"; }
registry_addr() { container inspect -f '{{(index .NetworkSettings.Networks "kind").IPAddress}}' kind-registry; }

if [ "${E2E_CI:-}" = true ]; then
  # shellcheck source=scripts/ci/e2e/hooks.sh
  . scripts/ci/e2e/hooks.sh
fi

work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
mkdir -p "$(dirname "${KUBECONFIG}")"

echo "::: kind cluster ${KIND_NAME} (${KIND_RUNTIME})"
kindctl delete cluster --name "${KIND_NAME}" >/dev/null 2>&1 || true
prepare_kind_config "${work}/kind.yaml"
create_cluster "${work}/kind.yaml"
after_create
kubectl get nodes

echo "::: manifests artifact (registry:${REGISTRY_VERSION})"
container rm -f kind-registry >/dev/null 2>&1 || true
# shellcheck disable=SC2046 # the arguments are words
container run -d --name kind-registry $(registry_run_args) "$(registry_image)" >/dev/null
registry_ready=false
for _ in $(seq 1 30); do
  if curl -fsS -o /dev/null http://localhost:5000/v2/ 2>/dev/null; then
    registry_ready=true
    break
  fi
  sleep 1
done
if [ "${registry_ready}" != true ]; then
  echo "::error::the registry does not answer on localhost:5000" >&2
  container ps -a --filter name=kind-registry >&2 || true
  container logs kind-registry >&2 || true
  exit 1
fi
./scripts/kind/push.sh
KIND_ARTIFACT_URL="oci://$(registry_addr):5000/manifests"
export KIND_ARTIFACT_URL

api_host="$(api_host)"
echo "::: API server of the node: ${api_host}"
KIND_VARS+=("KIND_API_HOST=${api_host}")
if declare -F extra_kind_vars >/dev/null; then extra_kind_vars; fi

# Cilium first, as on the real cluster (readme.md, Bootstrap): the nodes have no network and Flux cannot start without it. The
# HelmRelease of k8s/infra/cilium takes the release over once Flux runs (gitops-infra-cilium), so only the flags that the
# bootstrap needs are given here, and the node's address in place of Talos' KubePrism.
echo "::: Cilium (bootstrap)"
cilium_url="${CILIUM_CHART_URL:-$(yq 'select(.kind == "OCIRepository") | .spec.url' k8s/infra/cilium/helm-repository.yaml | flux_defaults)}"
cilium_version="$(yq 'select(.kind == "OCIRepository") | .spec.ref.tag' k8s/infra/cilium/helm-repository.yaml)"
# pinned by digest, the chart is pulled by it: the mirror keeps such a chart under its digest, not under the version tag
cilium_digest="$(yq 'select(.kind == "OCIRepository") | .spec.ref.digest // ""' k8s/infra/cilium/helm-repository.yaml)"
cilium_chart="${cilium_url}"
cilium_version_args=(--version "${cilium_version}")
if [[ -n "${cilium_digest}" ]]; then
  cilium_chart="${cilium_url}@${cilium_digest}"
  cilium_version_args=()
fi
helm install cilium "${cilium_chart}" ${cilium_version_args[@]+"${cilium_version_args[@]}"} --namespace kube-system \
  --set ipam.mode=kubernetes \
  --set kubeProxyReplacement=true \
  --set securityContext.capabilities.ciliumAgent="{CHOWN,KILL,NET_ADMIN,NET_RAW,IPC_LOCK,SYS_ADMIN,SYS_RESOURCE,DAC_OVERRIDE,FOWNER,SETGID,SETUID}" \
  --set securityContext.capabilities.cleanCiliumState="{NET_ADMIN,SYS_ADMIN,SYS_RESOURCE}" \
  --set cgroup.autoMount.enabled=false \
  --set cgroup.hostRoot=/sys/fs/cgroup \
  --set k8sServiceHost="${api_host}" \
  --set k8sServicePort=6443 \
  --set routingMode=native \
  --set autoDirectNodeRoutes=true \
  --set enableIPv4Masquerade=true \
  --set ipMasqAgent.enabled=false \
  --set ipv4NativeRoutingCIDR=10.200.0.0/16 \
  --set operator.replicas=1
kubectl rollout status -n kube-system ds/cilium --timeout=6m
kubectl rollout status -n kube-system deploy/cilium-operator --timeout=3m
kubectl wait --for=condition=Ready node --all --timeout=3m

echo "::: flux-operator"
operator_url="$(yq 'select(.kind == "OCIRepository") | .spec.url' k8s/infra/bootstrap/flux-system/helm-repository.yaml | flux_defaults)"
operator_version="$(yq 'select(.kind == "OCIRepository") | .spec.ref.tag' k8s/infra/bootstrap/flux-system/helm-repository.yaml)"
operator_digest="$(yq 'select(.kind == "OCIRepository") | .spec.ref.digest // ""' k8s/infra/bootstrap/flux-system/helm-repository.yaml)"
operator_chart="${operator_url}"
operator_version_args=(--version "${operator_version}")
if [[ -n "${operator_digest}" ]]; then
  operator_chart="${operator_url}@${operator_digest}"
  operator_version_args=()
fi
helm install flux-operator "${operator_chart}" ${operator_version_args[@]+"${operator_version_args[@]}"} \
  --namespace flux-system --create-namespace --wait --timeout 3m

kubectl -n flux-system create configmap kind-vars "${KIND_VARS[@]/#/--from-literal=}" --dry-run=client -o yaml | kubectl apply -f -
before_flux

echo "::: FluxInstance of k8s/clusters/${OVERLAY}, syncing ${KIND_ARTIFACT_URL}:latest"
kubectl kustomize "k8s/clusters/${OVERLAY}" |
  yq 'select(.kind == "FluxInstance") | .spec.sync.kind = "OCIRepository" | .spec.sync.url = strenv(KIND_ARTIFACT_URL) | .spec.sync.ref = "latest" | .spec.sync.interval = "1m"' \
    >"${work}/flux-instance.yaml"
kubectl apply -f "${work}/flux-instance.yaml"
kubectl wait --for=condition=Ready fluxinstance/flux -n flux-system --timeout=5m

echo "::: Flux is up. Next: scripts/kind/verify.sh (to try a change: scripts/kind/push.sh, then flux reconcile source oci flux-system). kubectl: export KUBECONFIG=${KUBECONFIG}"
