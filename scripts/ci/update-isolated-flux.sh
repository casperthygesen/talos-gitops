#!/usr/bin/env bash
# Render the Flux of the homelab-runners cluster at the distribution.version of the homelab FluxInstance, so that its controller
# images, pinned by digest, are the ones in .github/mirror/mirrored-images.yaml. Needs flux, yq (mise.toml) and PyYAML.
set -euo pipefail

version="$(yq '.spec.distribution.version' k8s/clusters/homelab/flux-instance.yaml)"
out=k8s/clusters/homelab-runners/flux-system/rendered/gotk-components.yaml

manifests="$(flux install --export --version="v${version}" --components=source-controller,kustomize-controller,helm-controller | python3 scripts/ci/pin-flux-images.py)"
printf '%s\n' "${manifests}" > "${out}"
