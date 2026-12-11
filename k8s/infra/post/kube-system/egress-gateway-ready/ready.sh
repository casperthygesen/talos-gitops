#!/usr/bin/env bash
# Keeps portableinfo.cloud/egress-gateway-ready=true on the gateway nodes that have been Ready for 120 s and are not cordoned.
# Runs on every Node event and every 10 s, because the hold expires without an event. With no such node the labels stay:
# a gateway that may fail beats none.
set -uo pipefail
role=portableinfo.cloud/egress-gateway
ready=portableinfo.cloud/egress-gateway-ready
hold=120

reconcile() {
  touch /work/alive
  kubectl get nodes -l "${role}" -o json | jq -r --arg label "${ready}" --argjson hold "${hold}" --argjson now "$(date +%s)" '
    [.items[]
     | (.status.conditions[] | select(.type == "Ready")) as $condition
     | ($now - ($condition.lastTransitionTime | fromdateiso8601)) as $readyFor
     | (.spec.unschedulable // false) as $cordoned
     | {name: .metadata.name,
        eligible: ($condition.status == "True" and $readyFor >= $hold and ($cordoned | not)),
        labelled: (.metadata.labels[$label] == "true")}] as $gateways
    | ($gateways | any(.eligible)) as $anyEligible
    | $gateways[]
    | select($anyEligible and .eligible != .labelled)
    | "\(.eligible) \(.name)"' |
  while read -r eligible node; do
    echo "$(date -u +%FT%TZ) ${node}: eligible=${eligible}"
    if [ "${eligible}" = true ]; then
      # the Cilium agent copies the Node labels to the CiliumNode
      kubectl label node "${node}" "${ready}=true" --overwrite
    else
      # the agent of a dead node cannot clear its CiliumNode; the Node keeps the label until that worked, so the next pass retries
      kubectl label ciliumnode "${node}" "${ready}-" && kubectl label node "${node}" "${ready}-"
    fi
  done
}

{ kubectl get nodes -l "${role}" --watch-only -o name & while true; do echo; sleep 10; done; } |
  while read -r _; do reconcile; done
