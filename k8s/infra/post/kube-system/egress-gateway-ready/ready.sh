#!/usr/bin/env bash
# Keeps portableinfo.cloud/egress-gateway-ready=true on the gateway nodes that have been Ready for 120 s and are not cordoned.
# Runs on every Node event and every 10 s, because the hold expires without an event. With no such node the labels stay:
# a gateway that may fail beats none.
set -uo pipefail
role=portableinfo.cloud/egress-gateway
ready=portableinfo.cloud/egress-gateway-ready

k() { kubectl --request-timeout=10s "$@"; }

reconcile() {
  touch /work/alive
  k get nodes -l "${role}" -o json | jq -r --arg l "${ready}" --argjson now "$(date +%s)" '
    [.items[]
     | (.status.conditions[] | select(.type == "Ready")) as $c
     | {name: .metadata.name,
        ok: ($c.status == "True" and $now - ($c.lastTransitionTime | fromdateiso8601) >= 120 and (.spec.unschedulable | not)),
        on: (.metadata.labels[$l] == "true")}] as $g
    | if any($g[]; .ok) then $g[] | select(.ok != .on) | "\(.ok) \(.name)" else empty end' |
  while read -r ok node; do
    echo "$(date -u +%FT%TZ) ${node}: eligible=${ok}"
    if [ "${ok}" = true ]; then
      # the Cilium agent copies the Node labels to the CiliumNode
      k label node "${node}" "${ready}=true" --overwrite
    else
      # the agent of a dead node cannot clear its CiliumNode; the Node keeps the label until that worked, so the next pass retries
      k label ciliumnode "${node}" "${ready}-" && k label node "${node}" "${ready}-"
    fi
  done
}

{ kubectl get nodes -l "${role}" --watch-only -o name & while true; do echo; sleep 10; done; } |
  while read -r _; do reconcile; done
