#!/bin/sh
# A Garage pod that got a new volume gets a new node id and leaves two things behind. Garage never deletes its GarageNode discovery object, and the
# old node never acknowledges a newer layout version, so the older version stays in the history. Both make every pod keep dialling the old address.
# The live nodes are the ids Garage reports as connected. skip-dead-nodes runs without allowMissingData: only the acknowledgement of nodes that are
# down advances, the sync trackers of live nodes are not forced.
set -eu

NS=registry-system
SERVICE=garage
MIN_AGE=600
API="http://garage.$NS.svc:3903/v2"

REPLICAS=$(kubectl get statefulset garage -n "$NS" -o jsonpath='{.spec.replicas}')
if [ "$REPLICAS" = 0 ]; then
  echo "Skipping: Garage is scaled to zero"
  exit 0
fi

# separate assignments: a failed call must fail the Job, not look like an empty answer
PODS=$(kubectl get pods -n "$NS" -l app.kubernetes.io/name=garage -o json)
READY=$(printf '%s' "$PODS" | jq '[.items[] | select(.metadata.name | test("^garage-[0-9]+$"))
  | select(any(.status.conditions[]?; .type == "Ready" and .status == "True"))] | length')
if [ "$READY" != "$REPLICAS" ]; then
  echo "Skipping: $READY of $REPLICAS Garage pods are ready"
  exit 0
fi

STATUS=$(curl -fsS -H "Authorization: Bearer $GARAGE_TOKEN" "$API/GetClusterStatus")
UP=$(printf '%s' "$STATUS" | jq -c '[.nodes[] | select(.isUp) | .id]')
# a view with fewer or more connected nodes than pods is not a state to change anything from
if [ "$(printf '%s' "$UP" | jq 'length')" != "$REPLICAS" ]; then
  echo "Skipping: Garage reports $(printf '%s' "$UP" | jq 'length') connected nodes, expected $REPLICAS"
  exit 0
fi

NODES=$(kubectl get garagenodes.deuxfleurs.fr -n "$NS" -l "garage.deuxfleurs.fr/service=$SERVICE" -o json)
STALE=$(printf '%s' "$NODES" | jq -r --argjson up "$UP" --argjson now "$(date +%s)" --argjson min "$MIN_AGE" '
  .items[] | select((.metadata.name as $n | $up | index($n) | not)
                    and ($now - (.metadata.creationTimestamp | fromdateiso8601) > $min)) | .metadata.name')
for NAME in $STALE; do
  echo "Deleting stale GarageNode $NAME"
  kubectl delete garagenodes.deuxfleurs.fr "$NAME" -n "$NS" --ignore-not-found
done

HISTORY=$(curl -fsS -H "Authorization: Bearer $GARAGE_TOKEN" "$API/GetClusterLayoutHistory")
# the history also lists retired versions (Historical); skip-dead-nodes is rejected unless a Current and a Draining one are live
if [ "$(printf '%s' "$HISTORY" | jq '[.versions[] | select(.status != "Historical")] | length')" -lt 2 ]; then
  echo "One live layout version, nothing to skip"
  exit 0
fi
printf '%s' "$HISTORY" | jq -c '{currentVersion, minAck, versions}'
curl -fsS -X POST -H "Authorization: Bearer $GARAGE_TOKEN" -H "Content-Type: application/json" \
  -d "{\"version\": $(printf '%s' "$HISTORY" | jq '.currentVersion'), \"allowMissingData\": false}" "$API/ClusterLayoutSkipDeadNodes"
echo
curl -fsS -H "Authorization: Bearer $GARAGE_TOKEN" "$API/GetClusterLayoutHistory" | jq -c '{currentVersion, minAck, versions}'
