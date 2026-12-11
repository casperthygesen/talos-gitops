#!/usr/bin/env bash
# Keeps portableinfo.cloud/egress-gateway-ready=true on the gateway nodes that have been Ready for at least HOLD seconds.
set -euo pipefail
role=portableinfo.cloud/egress-gateway
ready=portableinfo.cloud/egress-gateway-ready
hold=120

nodes=$(kubectl get nodes -l "${role}" -o json | jq -r --argjson now "$(date +%s)" --argjson hold "${hold}" '
  .items[]
  | (.status.conditions[] | select(.type == "Ready")) as $c
  | [.metadata.name,
     ($c.status == "True" and ($now - ($c.lastTransitionTime | fromdateiso8601)) >= $hold)]
  | @tsv')

# A failed write must not stop the other gateways: every node is reconciled, then the run fails.
rc=0
while IFS=$'\t' read -r node ok; do
  [ -n "${node}" ] || continue
  # Cilium reads the labels of the CiliumNode for the policy, so both objects carry the label.
  # Both are written on every run: a run that stopped between them is repaired by the next one.
  if [ "${ok}" = true ]; then
    kubectl label node "${node}" "${ready}=true" --overwrite || rc=1
    kubectl label ciliumnode "${node}" "${ready}=true" --overwrite || rc=1
  else
    kubectl label ciliumnode "${node}" "${ready}-" || rc=1
    kubectl label node "${node}" "${ready}-" || rc=1
  fi
done <<< "${nodes}"
exit "${rc}"
