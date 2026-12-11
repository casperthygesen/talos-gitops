#!/bin/sh
# The chart grants every key read and write on its buckets. This key gets read only: the R2 sync of the fileserver (zone egress). Idempotent.
set -e

SERVICE_DNS=garage-headless.garage-system.svc.cluster.local

# The node id of a pod, once its admin API answers
get_node_id() {
  while true; do
    RESPONSE=$(wget -q -O - --header "Authorization: Bearer $GARAGE_ADMIN_TOKEN" \
      "http://$1:3903/v2/GetNodeInfo?node=self" 2>/dev/null) || true
    ID=$(printf '%s' "$RESPONSE" | sed -n -E 's/.*"nodeId":\s*"([a-fA-F0-9]+)".*/\1/p' | head -n 1)
    if [ -n "$ID" ]; then
      echo "$ID"
      return 0
    fi
    echo "Waiting for $1..." >&2
    sleep 5
  done
}

COORD_HOST="garage-0.${SERVICE_DNS}"
GARAGE_RPC_HOST="$(get_node_id "$COORD_HOST")@${COORD_HOST}:3901"
run_garage() {
  /shared/garage -h "$GARAGE_RPC_HOST" "$@"
}

# GK plus 24 hex characters, and 64 hex characters, are what Garage accepts
if ! echo "$KEY_ID" | grep -qE '^GK[0-9a-fA-F]{24}$'; then
  echo "ERROR: the key id must be GK followed by 24 hex characters"
  exit 1
fi
if ! echo "$SECRET_KEY" | grep -qE '^[0-9a-fA-F]{64}$'; then
  echo "ERROR: the secret key must be 64 hex characters"
  exit 1
fi
run_garage key import "$KEY_ID" "$SECRET_KEY" --yes -n fileserver-sync || true
run_garage bucket allow fileserver --key "$KEY_ID" --read
run_garage bucket info fileserver
echo "Done."
