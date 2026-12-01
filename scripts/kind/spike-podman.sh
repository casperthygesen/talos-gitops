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

export CILIUM_OPERATOR_REPLICAS=1
POD_IP="${node_ip}" envsubst '${POD_IP}' <scripts/ci/e2e/cilium-values.yaml >"${work}/cilium-e2e-values.yaml"
url="$(flux envsubst <k8s/infra/cilium/helm-repository.yaml | yq 'select(.kind == "OCIRepository") | .spec.url')"
version="$(yq 'select(.kind == "OCIRepository") | .spec.ref.tag' k8s/infra/cilium/helm-repository.yaml)"
echo "${url} ${version}"

if [ "${ADOPT:-0}" = 1 ]; then
    echo "::: helm install cilium with the bootstrap flags of readme.md (kind: API server and pod CIDR differ)"
    helm install cilium "${url}" --version "${version}" --namespace kube-system \
        --set ipam.mode=kubernetes \
        --set kubeProxyReplacement=true \
        --set securityContext.capabilities.ciliumAgent="{CHOWN,KILL,NET_ADMIN,NET_RAW,IPC_LOCK,SYS_ADMIN,SYS_RESOURCE,DAC_OVERRIDE,FOWNER,SETGID,SETUID}" \
        --set securityContext.capabilities.cleanCiliumState="{NET_ADMIN,SYS_ADMIN,SYS_RESOURCE}" \
        --set cgroup.autoMount.enabled=false \
        --set cgroup.hostRoot=/sys/fs/cgroup \
        --set k8sServiceHost="${node_ip}" \
        --set k8sServicePort=6443 \
        --set routingMode=native \
        --set autoDirectNodeRoutes=true \
        --set enableIPv4Masquerade=true \
        --set ipMasqAgent.enabled=false \
        --set ipv4NativeRoutingCIDR=10.200.0.0/16 \
        --set operator.replicas=1
else
    echo "::: helm install cilium with the HelmRelease values plus the e2e overrides"
    yq 'select(.kind == "HelmRelease") | .spec.values' k8s/infra/cilium/helm-release.yaml | flux envsubst >"${work}/cilium-values.yaml"
    helm install cilium "${url}" --version "${version}" --namespace kube-system \
        --values "${work}/cilium-values.yaml" --values "${work}/cilium-e2e-values.yaml"
fi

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

if [ "${ADOPT:-0}" = 1 ]; then
    echo "::: flux controllers, then the real cilium and coredns HelmReleases (kind-specific values patched in)"
    flux install --components=source-controller,helm-controller
    kubectl rollout status -n flux-system deploy/source-controller deploy/helm-controller --timeout=3m

    kubectl kustomize k8s/infra/cilium | flux envsubst |
        yq '(select(.kind == "HelmRelease") | .spec.values) *= load("'"${work}"'/cilium-e2e-values.yaml")' >"${work}/cilium.yaml"
    # kind's service subnet is 10.201.0.0/16 (scripts/kind.yaml), so kube-dns is 10.201.0.10 and not the 10.96.0.10 of Talos
    printf 'service:\n  clusterIP: 10.201.0.10\nreplicaCount: 1\n' >"${work}/coredns-kind-values.yaml"
    kubectl kustomize k8s/infra/coredns | flux envsubst |
        yq '(select(.kind == "HelmRelease") | .spec.values) *= load("'"${work}"'/coredns-kind-values.yaml")' >"${work}/coredns.yaml"
    kubectl apply -f "${work}/cilium.yaml" -f "${work}/coredns.yaml"

    kubectl wait -n kube-system helmrelease/cilium helmrelease/coredns --for=condition=Ready --timeout=12m
    helm -n kube-system history cilium
    kubectl -n kube-system get deploy coredns -o jsonpath='{.metadata.labels.app\.kubernetes\.io/managed-by}{" "}{.spec.template.spec.containers[0].image}{"\n"}'
    kubectl -n kube-system get ds cilium -o jsonpath='{.metadata.labels.app\.kubernetes\.io/managed-by}{"\n"}'
    kubectl -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg status --brief
    kubectl -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg status | grep -E 'Encryption|KubeProxyReplacement|Routing'
    kubectl get nodes

    echo "::: DNS and Service still work after the takeover"
    kubectl rollout status -n kube-system deploy/coredns --timeout=3m
    kubectl run dns --image=mirror.gcr.io/library/busybox --restart=Never --rm -i --command -- nslookup web.default.svc.cluster.local
    kubectl run curl2 --image=mirror.gcr.io/curlimages/curl --restart=Never --rm -i --command -- curl -fsS --max-time 20 -o /dev/null -w '%{http_code}\n' http://web
fi

failed=false
echo "::: PASS: kind on podman with the repo's Cilium works"
