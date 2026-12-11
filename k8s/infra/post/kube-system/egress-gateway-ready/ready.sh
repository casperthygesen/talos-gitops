#!/usr/bin/env bash
# Keeps portableinfo.cloud/egress-gateway-ready=true on the gateway nodes that are Ready, schedulable, answer on the kubelet port and
# have been stable for HOLD seconds. A Node event or a wake-up runs a reconcile; a wake-up also probes the kubelet ports.
# When no gateway is eligible the labels stay as they are: a gateway that may fail beats none.
set -uo pipefail
role=portableinfo.cloud/egress-gateway
ready=portableinfo.cloud/egress-gateway-ready
hold=120          # seconds a gateway must be Ready and probe-clean before it gets the label
wake=3            # seconds between probe rounds when no Node event arrives
probe_timeout=2
probe_fails=3     # consecutive failed probes that count as down
port=10250
heartbeat=/work/alive

log() { echo "$(date -u +%FT%TZ) $1 ${*:2}"; }
k() { kubectl --request-timeout=10s "$@"; }
# Logs when the message of a key changes, not on every wake-up: log_change LEVEL KEY MESSAGE
log_change() { [ "${lastmsg[$2]:-}" = "$3" ] || { lastmsg[$2]=$3; log "$1" "$2: $3"; }; }
unlabel() { log WARN "$2: remove ${ready} from the $1"; k label "$1" "$2" "${ready}-" || log ERROR "$2: FAILED to unlabel the $1"; }

declare -A fails last_down lastmsg verdict
probe_due=true

# A refused connection proves the host is up; only a timeout or an unreachable host counts as down.
probe() {
  local err
  # shellcheck disable=SC2016 # $1 and $2 expand in the inner bash
  err=$(timeout "${probe_timeout}" bash -c 'exec 3<>"/dev/tcp/$1/$2"' _ "$1" "${port}" 2>&1) && return 0
  [[ "${err}" == *"Connection refused"* ]]
}

reconcile() {
  local now rows cn node ip status age cordoned current f total dead=0 eligible=0 use_probe=true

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
  if [ -z "${rows}" ]; then log_change WARN all "no node has the label ${role}"; return 0; fi
  total=$(wc -l <<< "${rows}")

  if [ "${probe_due}" = true ]; then
    while IFS=$'\t' read -r node ip _; do
      [ "${ip}" != - ] || continue
      if probe "${ip}"; then fails[${node}]=0; else fails[${node}]=$(( ${fails[${node}]:-0} + 1 )); fi
    done <<< "${rows}"
  fi
  while IFS=$'\t' read -r node _; do
    [ "${fails[${node}]:-0}" -lt "${probe_fails}" ] || dead=$((dead + 1))
  done <<< "${rows}"
  # Every probe failing points at this pod's own network, not at the gateways: the Node conditions decide.
  if [ "${dead}" -eq "${total}" ]; then
    use_probe=false
    log_change WARN probes "all ${total} gateways fail the kubelet probe: ignored"
  else
    lastmsg[probes]=
  fi

  # A gateway with a label keeps it through 1 or 2 failed probes. One without a label waits for 120 s without a failed probe,
  # and so does one that was down; failures that are ignored above do not count.
  verdict=()
  while IFS=$'\t' read -r node ip status age cordoned current; do
    f=${fails[${node}]:-0}
    if [ "${use_probe}" = true ] && [ "${f}" -ge "${probe_fails}" ]; then
      last_down[${node}]=${now}; verdict[${node}]="kubelet port ${port} unreachable"
    elif [ "${use_probe}" = true ] && [ "${f}" -gt 0 ] && [ "${current}" != true ]; then
      last_down[${node}]=${now}; verdict[${node}]="kubelet probe failing"
    elif [ "${cordoned}" = true ]; then verdict[${node}]="cordoned"
    elif [ "${status}" != True ]; then verdict[${node}]="not Ready"
    elif [ "${age}" -lt "${hold}" ] || { [ "${use_probe}" = true ] && [ $((now - ${last_down[${node}]:-0})) -lt "${hold}" ]; }; then
      verdict[${node}]="not stable for ${hold}s yet"
    else
      verdict[${node}]=ok; eligible=$((eligible + 1))
    fi
  done <<< "${rows}"
  if [ "${eligible}" -eq 0 ]; then log_change WARN all "no gateway is eligible: labels unchanged"; else lastmsg[all]=; fi

  while IFS=$'\t' read -r node _ _ _ _ current; do
    if [ "${verdict[${node}]}" = ok ]; then
      log_change INFO "${node}" eligible
      # The Cilium agent copies the Node labels to the CiliumNode, so the Node label is enough here.
      [ "${current}" = true ] || { log INFO "${node}: set ${ready}=true on the Node"; k label node "${node}" "${ready}=true" --overwrite || log ERROR "${node}: FAILED to label the Node"; }
    else
      log_change WARN "${node}" "${verdict[${node}]}"
      [ "${eligible}" -gt 0 ] || continue
      # The CiliumNode first: its agent cannot do it when the node is down.
      ! grep -qxF "${node}" <<< "${cn}" || unlabel ciliumnode "${node}"
      [ "${current}" = - ] || unlabel node "${node}"
    fi
  done <<< "${rows}"
}

open_watch() { exec {wfd}< <(kubectl get nodes -l "${role}" --watch-only -o name 2>/dev/null); }

# A Node event reconciles at once without probing, so a burst of events cannot count as failed probes; a timeout also probes.
wait_event() {
  local rc=0
  probe_due=false
  read -r -t "${wake}" -u "${wfd}" _ || rc=$?
  if [ "${rc}" -eq 0 ]; then
    while read -r -t 0.2 -u "${wfd}" _; do :; done
  else
    probe_due=true
    if [ "${rc}" -le 128 ]; then
      # EOF: the watch ended (server timeout, API restart); open a new one
      exec {wfd}<&-
      sleep 1
      open_watch
    fi
  fi
}

# The watch is opened before the first reconcile, so no event falls between the two.
open_watch
while true; do
  touch "${heartbeat}"
  reconcile
  wait_event
done
