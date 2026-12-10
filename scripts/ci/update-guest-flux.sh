#!/usr/bin/env bash
# Render the Flux of the homelab-runners cluster at the distribution.version of the homelab FluxInstance, so that its controller
# images are the ones in .github/mirror/mirrored-images.yaml. Needs flux and yq (mise.toml).
set -euo pipefail

version="$(yq '.spec.distribution.version' k8s/clusters/homelab/flux-instance.yaml)"
out=k8s/clusters/mirror-runner-a/flux-system/rendered/gotk-components.yaml

manifests="$(flux install --export --version="v${version}" --components=source-controller,kustomize-controller,helm-controller)"
printf '%s\n' "${manifests}" > "${out}"
