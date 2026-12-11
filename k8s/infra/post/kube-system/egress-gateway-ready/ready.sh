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
  local nodes eligible labelled node
  nodes=$(kubectl get nodes -l "${role}" -o json) || return 0

  # names of the gateways that are Ready for at least HOLD seconds and not cordoned
  eligible=$(jq -r --argjson now "$(date +%s)" --argjson hold "${hold}" '
    .items[]
    | select(.spec.unschedulable | not)
    | select(any(.status.conditions[]; .type == "Ready" and .status == "True" and $now - (.lastTransitionTime | fromdateiso8601) >= $hold))
    | .metadata.name' <<< "${nodes}" | sort)
  # names of the gateways that carry the label
  labelled=$(jq -r --arg label "${ready}" '.items[] | select(.metadata.labels[$label] == "true") | .metadata.name' <<< "${nodes}" | sort)

  [ -n "${eligible}" ] || return 0

  # eligible without the label
  while read -r node; do
    echo "$(date -u +%FT%TZ) ${node}: eligible"
    # the Cilium agent copies the Node labels to the CiliumNode
    kubectl label node "${node}" "${ready}=true" --overwrite
  done < <(comm -23 <(printf '%s' "${eligible}") <(printf '%s' "${labelled}"))

  # labelled but not eligible
  while read -r node; do
    echo "$(date -u +%FT%TZ) ${node}: not eligible"
    # the agent of a dead node cannot clear its CiliumNode; the Node keeps the label until that worked, so the next pass retries
    kubectl label ciliumnode "${node}" "${ready}-" && kubectl label node "${node}" "${ready}-"
  done < <(comm -13 <(printf '%s' "${eligible}") <(printf '%s' "${labelled}"))
}

# The API server ends a watch now and then and kubectl exits when the API is unreachable: the watch is restarted after a pause.
{ while true; do kubectl get nodes -l "${role}" --watch-only -o name; sleep 5; done & while true; do echo; sleep 10; done; } |
  while read -r _; do reconcile; done
