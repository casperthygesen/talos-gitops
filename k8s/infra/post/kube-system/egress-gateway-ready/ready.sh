#!/usr/bin/env bash
# Keeps portableinfo.cloud/egress-gateway-ready=true on the gateway nodes that have been Ready for at least HOLD seconds.
set -euo pipefail
role=portableinfo.cloud/egress-gateway
ready=portableinfo.cloud/egress-gateway-ready
hold=120

kubectl get nodes -l "${role}" -o json | jq -r --argjson now "$(date +%s)" --argjson hold "${hold}" --arg ready "${ready}" '
  .items[]
  | (.status.conditions[] | select(.type == "Ready")) as $c
  | [.metadata.name,
     ($c.status == "True" and ($now - ($c.lastTransitionTime | fromdateiso8601)) >= $hold),
     (.metadata.labels[$ready] // "")]
  | @tsv' |
while IFS=$'\t' read -r node ok current; do
  # Cilium reads the labels of the CiliumNode for the policy, so both objects carry the label
  if [ "${ok}" = true ] && [ "${current}" != true ]; then
    kubectl label node "${node}" "${ready}=true" --overwrite
    kubectl label ciliumnode "${node}" "${ready}=true" --overwrite
  elif [ "${ok}" != true ] && [ -n "${current}" ]; then
    kubectl label node "${node}" "${ready}-"
    kubectl label ciliumnode "${node}" "${ready}-"
  fi
done
