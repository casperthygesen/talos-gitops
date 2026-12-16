#!/bin/sh
# Garage creates one GarageNode object per node id and never deletes it, so a pod that got a new volume leaves an object whose address
# the other pods keep dialling. The live nodes are the ids Garage itself reports as connected; every other object of the Garage
# service is deleted once it is old enough that a restarting pod has published its own.
set -eu

NS=registry-system
SERVICE=garage
MIN_AGE=600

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

STATUS=$(curl -fsS -H "Authorization: Bearer $GARAGE_PAGE_TOKEN" "http://garage.$NS.svc:3903/v2/GetClusterStatus")
UP=$(printf '%s' "$STATUS" | jq -c '[.nodes[] | select(.isUp) | .id]')
# a node that is up but missing here, or a view with an extra one, is not a state to delete from
if [ "$(printf '%s' "$UP" | jq 'length')" != "$REPLICAS" ]; then
  echo "Skipping: Garage reports $(printf '%s' "$UP" | jq 'length') connected nodes, expected $REPLICAS"
  exit 0
fi

NODES=$(kubectl get garagenodes.deuxfleurs.fr -n "$NS" -l "garage.deuxfleurs.fr/service=$SERVICE" -o json)
STALE=$(printf '%s' "$NODES" | jq -r --argjson up "$UP" --argjson now "$(date +%s)" --argjson min "$MIN_AGE" '
  .items[] | select((.metadata.name as $n | $up | index($n) | not)
                    and ($now - (.metadata.creationTimestamp | fromdateiso8601) > $min)) | .metadata.name')
if [ -z "$STALE" ]; then
  echo "No stale GarageNode objects ($REPLICAS live)"
  exit 0
fi
for NAME in $STALE; do
  echo "Deleting stale GarageNode $NAME"
  kubectl delete garagenodes.deuxfleurs.fr "$NAME" -n "$NS" --ignore-not-found
done
echo "Deleted $(printf '%s\n' "$STALE" | wc -l) stale GarageNode objects, $REPLICAS live"
