#!/usr/bin/env bash
# kind has no SOPS key, so k8s/clusters/kind/kustomization.yaml deletes every Secret that exists only encrypted. A Secret missing there
# keeps its Flux Kustomization from becoming Ready and the e2e job waits out its timeout. This fails at once instead: it builds the
# directory of each infra Kustomization of the homelab cluster that decrypts, and reports the SOPS Secrets that kind does not delete.
# Kustomizations that kind suspends by name are skipped, and so is the apps tier (suspended by its label). Needs kustomize and yq.
set -euo pipefail

kind=k8s/clusters/kind/kustomization.yaml
# the names of the Secrets in the delete patches: each is a `- target: {kind: Secret, name: X}` followed by `$patch: delete`
deleted="$(grep -A1 'kind: Secret$' "${kind}" | sed -n 's/^ *name: //p' | sort -u)"
# the `name: ^(a|b|c)$` selectors of the patches that set `suspend: true`
suspended="$(grep -B8 'suspend: true' "${kind}" | sed -n 's/^ *name: \^(\(.*\))\$$/\1/p' | tr '|' '\n')"

status=0
for file in k8s/clusters/homelab/gitops-infra-*.yaml; do
  [[ "$(yq -N '.spec.decryption.provider' "${file}")" == sops ]] || continue
  name="$(yq -N '.metadata.name' "${file}")"
  grep -qxF "${name}" <<< "${suspended}" && continue
  path="$(yq -N '.spec.path' "${file}" | sed 's#^\(\.\./\)*##')"
  while read -r secret; do
    [[ -n "${secret}" ]] || continue
    if ! grep -qxF "${secret}" <<< "${deleted}"; then
      echo "::error file=${kind}::Secret ${secret} (${path}, Kustomization ${name}) is SOPS encrypted and kind does not delete it: add a \$patch: delete for it" >&2
      status=1
    fi
  done < <(kustomize build "${path}" | yq -N 'select(.kind == "Secret" and has("sops")) | .metadata.name')
done
exit "${status}"
