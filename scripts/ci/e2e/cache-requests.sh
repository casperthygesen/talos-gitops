#!/usr/bin/env bash
# The tool cache of the e2e job (jdx/mise-action) must go through the in-cluster cache server, which counts the requests it serves.
# Usage: cache-requests.sh count               print the number of requests and uploads so far
#        cache-requests.sh check <before>      fail unless the count changed since <before> (the value of `count`)
# Needs ACTIONS_RESULTS_URL, which the runner sets to the cache server.
set -euo pipefail

count() {
  curl -fsS --max-time 20 "${ACTIONS_RESULTS_URL}metrics" | awk '/^cache_(requests|uploads)_total/ {n += $NF} END {print n + 0}'
}

case "${1:-}" in
  count)
    case "${ACTIONS_RESULTS_URL:-}" in
      # the build VM reaches the same cache server through its LAN address (gha-cache-lb)
      http://gha-cache.gha-cache-system.svc.cluster.local:* | http://192.168.1.250:*) ;;
      *)
        echo "::error::ACTIONS_RESULTS_URL is '${ACTIONS_RESULTS_URL:-unset}', not the in-cluster cache server"
        exit 1
        ;;
    esac
    count
    ;;
  check)
    before="${2:?usage: cache-requests.sh check <before>}"
    after="$(count)"
    echo "cache server requests and uploads: ${before} -> ${after}"
    # the counters restart at 0 when the cache server restarts, so a lower value is traffic too, as long as it is above 0
    if [ "${after}" -le 0 ] || [ "${after}" -eq "${before}" ]; then
      echo "::error::the mise cache did not go through the in-cluster cache server"
      exit 1
    fi
    ;;
  *)
    sed -n '2,5p' "$0" >&2
    exit 2
    ;;
esac
