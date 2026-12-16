#!/bin/sh
# A removed node never acknowledges a new layout version, so Garage keeps the older version in its history and every pod keeps dialling
# the removed node. skip-dead-nodes advances the acknowledgement of the nodes that are down, without allowMissingData: the sync trackers
# of live nodes are not forced, so a node that is still migrating keeps its old layout.
set -eu

NS=registry-system
API="http://garage.$NS.svc:3903/v2"

REPLICAS=$(kubectl get statefulset garage -n "$NS" -o jsonpath='{.spec.replicas}')
PODS=$(kubectl get pods -n "$NS" -l app.kubernetes.io/name=garage -o json)
READY=$(printf '%s' "$PODS" | jq '[.items[] | select(.metadata.name | test("^garage-[0-9]+$"))
  | select(any(.status.conditions[]?; .type == "Ready" and .status == "True"))] | length')
if [ "$REPLICAS" = 0 ] || [ "$READY" != "$REPLICAS" ]; then
  echo "Skipping: $READY of $REPLICAS Garage pods are ready"
  exit 0
fi

HISTORY=$(curl -fsS -H "Authorization: Bearer $GARAGE_TOKEN" "$API/GetClusterLayoutHistory")
printf '%s' "$HISTORY" | jq -c '{currentVersion, minAck, versions}'
CURRENT=$(printf '%s' "$HISTORY" | jq '.currentVersion')
if [ "$(printf '%s' "$HISTORY" | jq '.versions | length')" -lt 2 ]; then
  echo "Nothing to skip: one live layout version"
  exit 0
fi

curl -fsS -X POST -H "Authorization: Bearer $GARAGE_TOKEN" -H "Content-Type: application/json" \
  -d "{\"version\": $CURRENT, \"allowMissingData\": false}" "$API/ClusterLayoutSkipDeadNodes"
echo
curl -fsS -H "Authorization: Bearer $GARAGE_TOKEN" "$API/GetClusterLayoutHistory" | jq -c '{currentVersion, minAck, versions}'
