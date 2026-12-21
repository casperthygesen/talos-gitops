#!/usr/bin/env bash
# Asks the echo server on the LAN which source address it sees and fails unless that is an egress gateway address.
# A new pod can send its first packets before Cilium enforces the gateway policy (they leave with the pod or node address), so the
# check retries until a deadline that is shorter than the Job's activeDeadlineSeconds.
# Each run pushes its result to VMSingle for the Zones page; a run whose push fails fails too, so CronJobLastRunFailed reports a page that
# would otherwise show a stale result.
set -euo pipefail
url=http://192.168.1.200:8080/
gateways="192.168.1.218 192.168.1.219"
import_url=http://vmsingle-vm.victoria-metrics-system.svc:8428/api/v1/import/prometheus
window=40
pause=3

log() { echo "$(date -u +%FT%TZ) $1 ${*:2}"; }

# The source_ip label: a LAN address as is (the gateways and nodes, a short list), "other" for any other address (a pod address changes
# with every run), empty for none. The strict patterns also keep the echo server's text out of the import.
source_label() {
  if [[ $1 =~ ^192\.168\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; then
    echo "$1"
  elif [[ $1 =~ ^[0-9a-fA-F.:]+$ ]]; then
    echo other
  fi
}

push() {
  local success=$1 now
  now=$(date +%s)
  if ! {
    echo "egress_test_success ${success}"
    echo "egress_test_last_run_timestamp_seconds ${now}"
    if [ "${success}" = 1 ]; then echo "egress_test_last_success_timestamp_seconds ${now}"; fi
    echo "egress_test_source_info{source_ip=\"$(source_label "$2")\"} ${now}"
  } | curl -fsS --max-time 5 --data-binary @- "${import_url}"; then
    log ERROR "the result could not be pushed to ${import_url}"
    exit 1
  fi
}

attempt=0
problem=""
source_ip=""
while :; do
  attempt=$((attempt + 1))
  source_ip=""
  if ! body=$(curl -fsS --max-time 5 "${url}" 2>&1); then
    problem="no answer from ${url}: ${body}"
  else
    source_ip=$(sed -n 's/^RemoteAddr: \(.*\):[0-9]*$/\1/p' <<< "${body}" | head -n 1)
    if [ -z "${source_ip}" ]; then
      problem="the answer of ${url} has no RemoteAddr line"
    elif [[ " ${gateways} " == *" ${source_ip} "* ]]; then
      log INFO "the echo server saw ${source_ip}, an egress gateway address (attempt ${attempt})"
      push 1 "${source_ip}"
      exit 0
    else
      problem="the echo server saw ${source_ip}, not one of: ${gateways}"
    fi
  fi
  if [ "${SECONDS}" -ge "${window}" ]; then
    log ERROR "${problem} (${attempt} attempts in ${SECONDS}s)"
    push 0 "${source_ip}"
    exit 1
  fi
  log WARN "${problem} (attempt ${attempt}), retrying in ${pause}s"
  sleep "${pause}"
done
