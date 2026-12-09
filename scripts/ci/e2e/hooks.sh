#!/usr/bin/env bash
# The parts of the ARC runner (the e2e workflow, arc-talos-gitops-e2e) that scripts/kind/up.sh does not have on a laptop. Sourced by
# up.sh when E2E_CI=true (lib.sh sets the runtime and the kubeconfig for it). The kind node shares the network namespace of the
# runner pod, and the cluster's zot is reached by its service name (docs/registry-mirrors.md).
ZOT="${ZOT:-zot.registry-system.svc.cluster.local:5000}"
POD_IP="$(hostname -i | awk '{print $1}')"
export POD_IP

export OVERLAY=kind-ci # read by up.sh, which sources this file
# the node shares the network namespace of the runner pod, where Cilium reaches zot by its service name
export KIND_EXPERIMENTAL_DOCKER_NETWORK=host
export CILIUM_CHART_URL="oci://${ZOT}/quay.io/cilium/charts/cilium"

prepare_kind_config() {
  local image repo
  # a digest reference would not match the loaded image, so kind must use the tag only
  image="$(yq '.nodes[0].image' scripts/kind/kind.yaml)"
  repo="${image#mirror.gcr.io/}"
  repo="${repo%%:*}"
  skopeo copy "docker://${ZOT}/mirror.gcr.io/${repo}@${image#*@}" "docker-daemon:${image%@*}"
  # shellcheck disable=SC2016,SC2154 # the variable is for envsubst; work is up.sh's
  envsubst '${POD_IP}' <scripts/ci/e2e/kind-patch.yaml >"${work}/kind-patch.yaml"
  # shellcheck disable=SC2016 # yq syntax
  yq eval-all '. as $item ireduce ({}; . *+ $item)' scripts/kind/kind.yaml "${work}/kind-patch.yaml" |
    yq ".nodes[0].image = \"${image%@*}\"" >"$1"
}

create_cluster() {
  # kind fails to export the kubeconfig on the host network (no published API server port) but the cluster is complete, so
  # --retain it and read the admin kubeconfig from the node
  kindctl create cluster --name "${KIND_NAME}" --config "$1" --retain || true
  docker exec "${KIND_NODE}" test -f /etc/kubernetes/admin.conf
  docker exec "${KIND_NODE}" cat /etc/kubernetes/admin.conf >"${KUBECONFIG}"
}

# containerd in the node pulls through the cluster's zot only, like the Talos nodes (patches/shared/zot-mirrors.yaml)
after_create() { ./scripts/ci/e2e/zot-mirror.sh "${KIND_NODE}" /etc/ssl/certs/ca-certificates.crt; }

api_host() { echo "${POD_IP}"; }

# kind's CoreDNS has no zot Service (the zot release is suspended): the OCIRepositories get the address that the runner pod
# resolves for the real zot (k8s/clusters/kind-ci puts it in the CoreDNS HelmRelease)
extra_kind_vars() {
  local zot_host="${ZOT%%:*}" zot_ip
  zot_ip="$(getent hosts "${zot_host}" | awk '{print $1; exit}')"
  [ -n "${zot_ip}" ] || {
    echo "::error::${zot_host} does not resolve on the runner"
    exit 1
  }
  ZOT_IP="${zot_ip}"
  KIND_VARS+=("ZOT_IP=${zot_ip}")
}

# on the real cluster trust-manager creates this ConfigMap; the FluxInstance mounts it into source-controller
before_flux() {
  resolve_zot_in_coredns
  kubectl -n flux-system create configmap portableinfo-ca-bundle --from-file=ca-bundle.crt=/etc/ssl/certs/ca-certificates.crt \
    --dry-run=client -o yaml | kubectl apply -f -
}

# Flux needs zot before it can pull gitops-infra-bootstrap, and the CoreDNS HelmRelease (which also carries this entry, see
# k8s/clusters/kind-ci) only reconciles after bootstrap. So kubeadm's CoreDNS gets the entry first; Flux replaces it later.
resolve_zot_in_coredns() {
  local zot_host="${ZOT%%:*}"
  kubectl -n kube-system get configmap coredns -o jsonpath='{.data.Corefile}' |
    ZOT_IP="${ZOT_IP}" ZOT_HOST="${zot_host}" awk '
      /^[[:space:]]*kubernetes / && !done {
        print "    hosts {"; print "        " ENVIRON["ZOT_IP"] " " ENVIRON["ZOT_HOST"]; print "        fallthrough"; print "    }"; done = 1
      }
      { print }' >"${work}/Corefile"
  grep -q "${zot_host}" "${work}/Corefile" || {
    echo "::error::no kubernetes block in the CoreDNS Corefile"
    exit 1
  }
  kubectl -n kube-system create configmap coredns --from-file=Corefile="${work}/Corefile" --dry-run=client -o yaml |
    kubectl -n kube-system replace -f -
  kubectl -n kube-system rollout restart deployment/coredns
  kubectl -n kube-system rollout status deployment/coredns --timeout=2m
}

# The registry container holds the manifests artifact (scripts/kind/up.sh). On the host network of the runner pod it listens on the pod's address,
# which the node reaches too. The image comes through zot, like the kind node image.
registry_run_args() { echo "--network host"; }
registry_addr() { echo "${POD_IP}"; }
registry_image() {
  skopeo copy "docker://${ZOT}/mirror.gcr.io/library/registry:${REGISTRY_VERSION}" "docker-daemon:registry:${REGISTRY_VERSION}" >&2
  echo "registry:${REGISTRY_VERSION}"
}
