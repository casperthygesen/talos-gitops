#!/usr/bin/env bash
# Asks the echo server on the LAN which source address it sees and fails unless that is an egress gateway address.
set -euo pipefail
url=http://192.168.1.200:8080/
gateways="192.168.1.218 192.168.1.219"

log() { echo "$(date -u +%FT%TZ) $1 ${*:2}"; }

if ! body=$(curl -fsS --max-time 10 "${url}" 2>&1); then
  log ERROR "no answer from ${url}: ${body}"
  exit 1
fi

source_ip=$(sed -n 's/^RemoteAddr: \(.*\):[0-9]*$/\1/p' <<< "${body}" | head -n 1)
if [ -z "${source_ip}" ]; then
  log ERROR "the answer of ${url} has no RemoteAddr line"
  exit 1
fi

for gateway in ${gateways}; do
  if [ "${source_ip}" = "${gateway}" ]; then
    log INFO "the echo server saw ${source_ip}, an egress gateway address"
    exit 0
  fi
done
log ERROR "the echo server saw ${source_ip}, not one of: ${gateways}"
exit 1
