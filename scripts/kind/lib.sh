#!/usr/bin/env bash
# Shared by up.sh, down.sh and verify.sh (docs/kind.md). Sourced, not run.
#   KIND_RUNTIME     podman (default, rootful through sudo: Cilium cannot mount bpffs in a rootless user namespace) or docker
#   KIND_NAME        name of the cluster (default homelab)
#   KIND_KUBECONFIG  where the kubeconfig is written (default .kind/kubeconfig in the repository)

if [ "${E2E_CI:-}" = true ]; then
  # the ARC runner of the e2e workflow (scripts/ci/e2e/hooks.sh) has Docker and keeps the kubeconfig where kubectl looks
  KIND_RUNTIME="${KIND_RUNTIME:-docker}"
  KIND_KUBECONFIG="${KIND_KUBECONFIG:-${HOME}/.kube/config}"
fi
KIND_RUNTIME="${KIND_RUNTIME:-podman}"
KIND_NAME="${KIND_NAME:-homelab}"
# shellcheck disable=SC2034 # used by the scripts that source this
KIND_NODE="${KIND_NAME}-control-plane"
export KUBECONFIG="${KIND_KUBECONFIG:-${PWD}/.kind/kubeconfig}"

case "${KIND_RUNTIME}" in
podman)
  kindctl() { sudo env KIND_EXPERIMENTAL_PROVIDER=podman "$(command -v kind)" "$@"; }
  container() { sudo podman "$@"; }
  ;;
docker)
  kindctl() { command kind "$@"; }
  container() { docker "$@"; }
  ;;
*)
  echo "KIND_RUNTIME must be podman or docker, not '${KIND_RUNTIME}'" >&2
  exit 1
  ;;
esac

# the Flux variables of the repository's defaults, as flux envsubst would give them: oci://${ZOT_MIRROR_GHCR:=ghcr.io}/x is oci://ghcr.io/x
flux_defaults() { sed -E 's/\$\{[A-Za-z0-9_]+:=([^}]*)\}/\1/g'; }
