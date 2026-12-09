#!/usr/bin/env bash
# Push the k8s/ directory of the working tree, uncommitted changes included, to the registry of up.sh as the artifact that Flux
# syncs. Afterwards: flux reconcile source oci flux-system (or wait for the 1m interval).
#   ARTIFACT_PUSH   oci:// reference to push to (default: the local registry; the e2e runner sets the zot repository of up.sh)
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

cp -r k8s "${work}/k8s" # the Kustomizations refer to k8s/..., relative to the root of the artifact
target="${ARTIFACT_PUSH:-oci://localhost:5000/manifests:latest}"
insecure=()
case "${target}" in oci://localhost:*) insecure=(--insecure-registry) ;; esac
flux push artifact "${target}" --path="${work}" "${insecure[@]}" \
  --source="$(git config --get remote.origin.url || echo local)" --revision="local@sha1:$(git rev-parse HEAD)"
