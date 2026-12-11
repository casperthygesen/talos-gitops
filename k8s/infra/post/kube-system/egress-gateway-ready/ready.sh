#!/usr/bin/env bash
# Keeps portableinfo.cloud/egress-gateway-ready=true on the gateway nodes that are Ready, schedulable, answer on the kubelet port and
# have been stable for HOLD seconds. A Node event or the next wake-up runs a reconcile; every reconcile probes the kubelet port.
# When no gateway is eligible the labels stay as they are: a gateway that may fail beats none.
set -uo pipefail
role=portableinfo.cloud/egress-gateway
ready=portableinfo.cloud/egress-gateway-ready
hold=120          # seconds a node must be Ready and probe-clean before it gets the label
wake=3            # longest wait for a Node event
probe_gap=2       # shortest time between two probe rounds, so a burst of events counts as one failure
probe_timeout=2
probe_fails=3     # consecutive failed probes that count as down
port=10250
heartbeat=/work/alive

log() { echo "$(date -u +%FT%TZ) $1 ${*:2}"; }
k() { kubectl --request-timeout=10s "$@"; }

declare -A fails last_down lastmsg
last_probe=0
probes_ignored=false

# Logs when the state of a key changes, not on every wake-up: log_change LEVEL KEY STATE DETAIL
log_change() { [ "${lastmsg[$2]:-}" = "$3" ] || { lastmsg[$2]=$3; log "$1" "$2: $4"; }; }

# A refused connection proves the host is up; only a timeout or an unreachable host counts as down.
probe() {
  local err
  err=$(timeout "${probe_timeout}" bash -c 'exec 3<>"/dev/tcp/$1/$2"' _ "$1" "${port}" 2>&1) && return 0
  [[ "${err}" == *"Connection refused"* ]]
}

reconcile() {
  local now rows cn node ip status age cordoned current f reason
  local -a names=()
  local -A ips statuses ages cordons currents
  local total=0 dead=0 use_probe=true

  now=$(date +%s)
  rows=$(k get nodes -l "${role}" -o json | jq -r --argjson now "${now}" --arg ready "${ready}" '
    .items[]
    | (.status.conditions[] | select(.type == "Ready")) as $c
    | [.metadata.name,
       ([.status.addresses[] | select(.type == "InternalIP") | .address][0] // "-"),
       $c.status,
       ($now - ($c.lastTransitionTime | fromdateiso8601)),
       (.spec.unschedulable // false),
       (.metadata.labels[$ready] // "-")]
    | @tsv') || { log ERROR "cannot list the gateway nodes: labels unchanged"; return 1; }
  # CiliumNodes that carry the label; the agent of a dead node cannot clear its own.
  cn=$(k get ciliumnodes -l "${role}" -o json | jq -r --arg ready "${ready}" '
    .items[] | select(.metadata.labels[$ready] != null) | .metadata.name') ||
    { log ERROR "cannot list the gateway CiliumNodes: labels unchanged"; return 1; }

  if [ -z "${rows}" ]; then log_change WARN all none "no node has the label ${role}: nothing to do"; return 0; fi
  while IFS=$'\t' read -r node ip status age cordoned current; do
    names+=("${node}"); ips[${node}]=${ip}; statuses[${node}]=${status}; ages[${node}]=${age}
    cordons[${node}]=${cordoned}; currents[${node}]=${current}
  done <<< "${rows}"

  if [ $((now - last_probe)) -ge "${probe_gap}" ]; then
    last_probe=${now}
    for node in "${names[@]}"; do
      [ "${ips[${node}]}" != - ] || continue
      if probe "${ips[${node}]}"; then
        fails[${node}]=0
      else
        fails[${node}]=$(( ${fails[${node}]:-0} + 1 ))
      fi
    done
  fi

  for node in "${names[@]}"; do
    total=$((total + 1))
    [ "${fails[${node}]:-0}" -lt "${probe_fails}" ] || dead=$((dead + 1))
  done
  # Every probe failing points at this pod's own network, not at the gateways: fall back to the Node conditions.
  if [ "${dead}" -eq "${total}" ] && [ "${total}" -gt 0 ]; then
    use_probe=false
    if [ "${probes_ignored}" = false ]; then probes_ignored=true; log WARN "all ${total} gateways fail the kubelet probe: probes ignored, Node conditions decide"; fi
  elif [ "${probes_ignored}" = true ]; then
    probes_ignored=false; log INFO "kubelet probes answer again"
  fi

  local -A reasons states
  local eligible=0
  for node in "${names[@]}"; do
    f=${fails[${node}]:-0}
    reasons[${node}]="" states[${node}]=ok
    # The recovery hold restarts on every failure of an unlabelled gateway and on a declared-down one;
    # failures that are ignored because every gateway fails are not held against the gateways.
    if [ "${use_probe}" = true ] && { [ "${f}" -ge "${probe_fails}" ] || { [ "${f}" -gt 0 ] && [ "${currents[${node}]}" != true ]; }; }; then
      last_down[${node}]=${now}
    fi
    if [ "${cordons[${node}]}" = true ]; then states[${node}]=cordoned reasons[${node}]="cordoned"
    elif [ "${statuses[${node}]}" != True ]; then states[${node}]=not-ready reasons[${node}]="Ready=${statuses[${node}]} for ${ages[${node}]}s"
    elif [ "${use_probe}" = true ] && [ "${f}" -ge "${probe_fails}" ]; then states[${node}]=down reasons[${node}]="kubelet port ${port} unreachable (${f} probes)"
    elif [ "${use_probe}" = true ] && [ "${f}" -gt 0 ]; then states[${node}]=suspect${f} reasons[${node}]=suspect
    elif [ "${ages[${node}]}" -lt "${hold}" ]; then states[${node}]=holding reasons[${node}]="Ready for ${ages[${node}]}s (hold ${hold}s)"
    elif [ "${use_probe}" = true ] && [ -n "${last_down[${node}]:-}" ] && [ $((now - last_down[${node}])) -lt "${hold}" ]; then
      states[${node}]=holding reasons[${node}]="kubelet probe was down $((now - last_down[${node}]))s ago (hold ${hold}s)"
    fi
    # a labelled suspect node keeps its label, so it still counts
    case "${reasons[${node}]}" in
      "") eligible=$((eligible + 1)) ;;
      suspect) [ "${currents[${node}]}" != true ] || eligible=$((eligible + 1)) ;;
    esac
  done

  for node in "${names[@]}"; do
    reason=${reasons[${node}]}
    if [ "${reason}" = suspect ]; then
      # not down yet: keep the label as it is
      log_change WARN "${node}" "${states[${node}]}" "kubelet probe failed ${fails[${node}]}/${probe_fails}"
    elif [ -z "${reason}" ]; then
      log_change INFO "${node}" ok "eligible: Ready for ${ages[${node}]}s, kubelet probes clean"
      # The Cilium agent copies the Node labels to the CiliumNode, so the Node label is enough here.
      if [ "${currents[${node}]}" != true ]; then
        log INFO "${node}: set ${ready}=true on the Node"
        k label node "${node}" "${ready}=true" --overwrite || log ERROR "${node}: FAILED to label the Node"
      fi
    else
      log_change WARN "${node}" "${states[${node}]}" "${reason}"
      if [ "${currents[${node}]}" != - ] || grep -qxF "${node}" <<< "${cn}"; then
        # A gateway that is not eligible still beats none: with no eligible gateway the labels stay.
        if [ "${eligible}" -eq 0 ]; then
          log_change WARN all no-eligible "no gateway is eligible: labels unchanged"
          continue
        fi
        log WARN "${node}: ${reason}: remove ${ready} from the CiliumNode and the Node"
        # The CiliumNode first: its agent cannot do it when the node is down.
        k label ciliumnode "${node}" "${ready}-" || log ERROR "${node}: FAILED to unlabel the CiliumNode"
        k label node "${node}" "${ready}-" || log ERROR "${node}: FAILED to unlabel the Node"
      fi
    fi
  done
  [ "${eligible}" -eq 0 ] || lastmsg[all]=
}

open_watch() { exec {wfd}< <(kubectl get nodes -l "${role}" --watch-only -o name 2>/dev/null); }

wait_event() {
  local rc=0
  read -r -t "${wake}" -u "${wfd}" _ || rc=$?
  if [ "${rc}" -eq 0 ]; then
    while read -r -t 0.2 -u "${wfd}" _; do :; done
  elif [ "${rc}" -le 128 ]; then
    # EOF: the watch ended (server timeout, API restart); open a new one
    exec {wfd}<&-
    sleep 1
    open_watch
  fi
}

# The watch is opened before the first reconcile, so no event falls between the two.
open_watch
while true; do
  touch "${heartbeat}"
  reconcile
  wait_event
done
