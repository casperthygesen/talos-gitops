#!/usr/bin/env bash
# Asks the echo server on the LAN which source address it sees and fails unless that is an egress gateway address.
# A new pod can send its first packets before Cilium enforces the gateway policy (they leave with the pod or node address), so the
# check retries until a deadline that is shorter than the Job's activeDeadlineSeconds.
set -euo pipefail
url=http://192.168.1.200:8080/
gateways="192.168.1.218 192.168.1.219"
window=40
pause=3

log() { echo "$(date -u +%FT%TZ) $1 ${*:2}"; }

attempt=0
problem=""
while :; do
  attempt=$((attempt + 1))
  if ! body=$(curl -fsS --max-time 5 "${url}" 2>&1); then
    problem="no answer from ${url}: ${body}"
  else
    source_ip=$(sed -n 's/^RemoteAddr: \(.*\):[0-9]*$/\1/p' <<< "${body}" | head -n 1)
    if [ -z "${source_ip}" ]; then
      problem="the answer of ${url} has no RemoteAddr line"
    elif [[ " ${gateways} " == *" ${source_ip} "* ]]; then
      log INFO "the echo server saw ${source_ip}, an egress gateway address (attempt ${attempt})"
      exit 0
    else
      problem="the echo server saw ${source_ip}, not one of: ${gateways}"
    fi
  fi
  if [ "${SECONDS}" -ge "${window}" ]; then
    log ERROR "${problem} (${attempt} attempts in ${SECONDS}s)"
    exit 1
  fi
  log WARN "${problem} (attempt ${attempt}), retrying in ${pause}s"
  sleep "${pause}"
done
