#!/usr/bin/env bash
# Push the k8s/ directory of the working tree, uncommitted changes included, to the registry of up.sh as the artifact that Flux
# syncs. Afterwards: flux reconcile source oci flux-system (or wait for the 1m interval).
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT

cp -r k8s "${work}/k8s" # the Kustomizations refer to k8s/..., relative to the root of the artifact
flux push artifact "oci://localhost:5000/manifests:latest" --path="${work}" --insecure-registry \
  --source="$(git config --get remote.origin.url || echo local)" --revision="local@sha1:$(git rev-parse HEAD)"
