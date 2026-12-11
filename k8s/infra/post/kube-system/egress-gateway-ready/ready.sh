#!/usr/bin/env bash
# Keeps portableinfo.cloud/egress-gateway-ready=true on the gateway nodes that have been Ready for at least HOLD seconds.
set -euo pipefail
role=portableinfo.cloud/egress-gateway
ready=portableinfo.cloud/egress-gateway-ready
hold=120

log() { echo "$(date -u +%FT%TZ) $1 ${*:2}"; }

# node, Ready for at least HOLD seconds, Ready status, seconds since the last Ready transition
nodes=$(kubectl get nodes -l "${role}" -o json | jq -r --argjson now "$(date +%s)" --argjson hold "${hold}" '
  .items[]
  | (.status.conditions[] | select(.type == "Ready")) as $c
  | ($now - ($c.lastTransitionTime | fromdateiso8601)) as $age
  | [.metadata.name, ($c.status == "True" and $age >= $hold), $c.status, $age]
  | @tsv')

if [ -z "${nodes}" ]; then
  log WARN "no node has the label ${role}: nothing to do"
  exit 0
fi

# A failed write must not stop the other gateways: every node is reconciled, then the run fails.
rc=0
while IFS=$'\t' read -r node ok status age; do
  [ -n "${node}" ] || continue
  # Cilium reads the labels of the CiliumNode for the policy, so both objects carry the label.
  # Both are written on every run: a run that stopped between them is repaired by the next one.
  if [ "${ok}" = true ]; then
    log INFO "${node}: Ready for ${age}s (hold ${hold}s): set ${ready}=true on the Node and the CiliumNode"
    kubectl label node "${node}" "${ready}=true" --overwrite || { log ERROR "${node}: FAILED to label the Node"; rc=1; }
    kubectl label ciliumnode "${node}" "${ready}=true" --overwrite || { log ERROR "${node}: FAILED to label the CiliumNode"; rc=1; }
  else
    log WARN "${node}: Ready=${status} for ${age}s (hold ${hold}s): remove ${ready} from the CiliumNode and the Node"
    kubectl label ciliumnode "${node}" "${ready}-" || { log ERROR "${node}: FAILED to unlabel the CiliumNode"; rc=1; }
    kubectl label node "${node}" "${ready}-" || { log ERROR "${node}: FAILED to unlabel the Node"; rc=1; }
  fi
done <<< "${nodes}"

if [ "${rc}" -eq 0 ]; then log INFO "done"; else log ERROR "finished with errors"; fi
exit "${rc}"
