#!/usr/bin/env bash
# Set the tags of the Flux controllers in .github/mirror/mirrored-images.yaml to those of distribution.version in the FluxInstance.
# Needs flux-operator and yq (mise.toml).
set -euo pipefail

list=.github/mirror/mirrored-images.yaml
images="$(flux-operator build instance -f k8s/clusters/homelab/flux-instance.yaml |
  yq -N 'select(.kind == "Deployment") | .spec.template.spec.containers[].image')"

while IFS=: read -r name tag; do
  export REGISTRY="${name%%/*}" REPO="${name#*/}" TAG="${tag}"
  # yq would add a missing entry without its comments and verify rule
  yq -e '.[strenv(REGISTRY)].images[strenv(REPO)] | length == 1' "${list}" > /dev/null || {
    echo "${list}: expected one tag for ${name}, add it by hand" >&2
    exit 1
  }
  yq -i '.[strenv(REGISTRY)].images[strenv(REPO)][0] = strenv(TAG)' "${list}"
done <<< "${images}"
