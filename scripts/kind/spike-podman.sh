#!/usr/bin/env bash
# Spike: does kind on podman run the repo's Cilium config, with no kube-proxy, like scripts/kind.yaml does in the e2e?
# Same steps as the e2e (kind create, helm install cilium from k8s/infra/cilium + scripts/ci/e2e/cilium-values.yaml), minus the
# CI-only parts (host network, POD_IP kubeadm patches, zot). Not a permanent script; the real one is scripts/kind/up.sh.
#   ROOTFUL=1  run kind and podman through sudo (Cilium cannot mount bpffs in a rootless user namespace)
#   KEEP=1     keep the cluster on success; on failure the cluster is always kept for debugging
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

name=spike
work="$(mktemp -d)"
export KUBECONFIG="/tmp/kind-${name}.kubeconfig"

if [ "${ROOTFUL:-0}" = 1 ]; then
  kind_cmd=(sudo env KIND_EXPERIMENTAL_PROVIDER=podman kind)
  podman_cmd=(sudo podman)
else
  export KIND_EXPERIMENTAL_PROVIDER=podman
  kind_cmd=(kind)
  podman_cmd=(podman)
fi

failed=true
on_exit() {
  if [ "${failed}" = true ]; then
    echo "::: FAILED, collecting diagnostics (cluster ${name} kept, KUBECONFIG=${KUBECONFIG})"
    kubectl get nodes,pods -A -o wide || true
    kubectl -n kube-system logs ds/cilium --all-containers --tail=40 || true
    kubectl -n kube-system logs deploy/cilium-operator --tail=20 || true
  elif [ "${KEEP:-0}" != 1 ]; then
    "${kind_cmd[@]}" delete cluster --name "${name}"
  fi
  rm -rf "${work}"
}
trap on_exit EXIT

echo "::: kind config (scripts/kind.yaml without the CI-only kubeadm patches)"
yq 'del(.kubeadmConfigPatches)' scripts/kind.yaml > "${work}/kind.yaml"

echo "::: kind create cluster ($("${podman_cmd[@]}" --version), rootful=${ROOTFUL:-0})"
"${kind_cmd[@]}" delete cluster --name "${name}" 2>/dev/null || true
rm -f "${KUBECONFIG}"
"${kind_cmd[@]}" create cluster --name "${name}" --config "${work}/kind.yaml" --kubeconfig "${KUBECONFIG}" --wait 0s
sudo chown "$(id -u):$(id -g)" "${KUBECONFIG}" 2>/dev/null || true

node="${name}-control-plane"
node_ip="$("${podman_cmd[@]}" inspect -f '{{(index .NetworkSettings.Networks "kind").IPAddress}}' "${node}")"
echo "::: node ${node} at ${node_ip}"

echo "::: cilium values (the HelmRelease values with their defaults, plus the e2e overrides)"
export CILIUM_OPERATOR_REPLICAS=1
yq 'select(.kind == "HelmRelease") | .spec.values' k8s/infra/cilium/helm-release.yaml | flux envsubst > "${work}/cilium-values.yaml"
POD_IP="${node_ip}" envsubst '${POD_IP}' < scripts/ci/e2e/cilium-values.yaml > "${work}/cilium-e2e-values.yaml"

echo "::: helm install cilium"
url="$(flux envsubst < k8s/infra/cilium/helm-repository.yaml | yq 'select(.kind == "OCIRepository") | .spec.url')"
version="$(yq 'select(.kind == "OCIRepository") | .spec.ref.tag' k8s/infra/cilium/helm-repository.yaml)"
echo "${url} ${version}"
helm install cilium "${url}" --version "${version}" --namespace kube-system \
  --values "${work}/cilium-values.yaml" --values "${work}/cilium-e2e-values.yaml"

echo "::: wait for cilium"
kubectl rollout status -n kube-system ds/cilium --timeout=6m
kubectl rollout status -n kube-system deploy/cilium-operator --timeout=3m
kubectl wait --for=condition=Ready node --all --timeout=3m
kubectl -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg status --brief

echo "::: pod to ClusterIP service (kube-proxy replacement)"
kubectl rollout status -n kube-system deploy/coredns --timeout=3m
kubectl create deployment web --image=mirror.gcr.io/library/nginx:alpine
kubectl expose deployment web --port=80
kubectl rollout status deploy/web --timeout=3m
kubectl run curl --image=mirror.gcr.io/curlimages/curl --restart=Never --rm -i --command -- curl -fsS --max-time 20 http://web

failed=false
echo "::: PASS: kind on podman with the repo's Cilium works"
