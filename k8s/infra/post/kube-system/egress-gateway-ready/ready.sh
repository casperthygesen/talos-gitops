#!/usr/bin/env bash
# Keeps portableinfo.cloud/egress-gateway-ready=true on the gateway nodes that have been Ready for at least HOLD seconds.
set -euo pipefail
role=portableinfo.cloud/egress-gateway
ready=portableinfo.cloud/egress-gateway-ready
hold=120

kubectl get nodes -l "${role}" -o json | jq -r --argjson now "$(date +%s)" --argjson hold "${hold}" '
  .items[]
  | (.status.conditions[] | select(.type == "Ready")) as $c
  | [.metadata.name,
     ($c.status == "True" and ($now - ($c.lastTransitionTime | fromdateiso8601)) >= $hold)]
  | @tsv' |
while IFS=$'\t' read -r node ok; do
  # Cilium reads the labels of the CiliumNode for the policy, so both objects carry the label.
  # Both are written on every run: a run that stopped between them is repaired by the next one.
  if [ "${ok}" = true ]; then
    kubectl label node "${node}" "${ready}=true" --overwrite
    kubectl label ciliumnode "${node}" "${ready}=true" --overwrite
  else
    kubectl label ciliumnode "${node}" "${ready}-"
    kubectl label node "${node}" "${ready}-"
  fi
done
