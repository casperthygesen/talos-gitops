#!/bin/sh
# Garage creates one GarageNode object per node id and never deletes it, so a pod that got a new volume leaves an object whose address
# the other pods keep dialling. Keep the newest object per Garage pod whose address is the pod's IP; delete the rest once they are old enough
# that a restarting pod has published its own.
set -eu

NS=registry-system
MIN_AGE=600

REPLICAS=$(kubectl get statefulset garage -n "$NS" -o jsonpath='{.spec.replicas}')
PODS=$(kubectl get pods -n "$NS" -l app.kubernetes.io/name=garage -o json |
  jq -c '[.items[] | select(.metadata.name | test("^garage-[0-9]+$"))
          | select(any(.status.conditions[]?; .type == "Ready" and .status == "True"))
          | {name: .metadata.name, ip: .status.podIP}]')
READY=$(printf '%s' "$PODS" | jq 'length')
if [ "$READY" != "$REPLICAS" ]; then
  echo "Skipping: $READY of $REPLICAS Garage pods are ready"
  exit 0
fi

NODES=$(kubectl get garagenodes.deuxfleurs.fr -n "$NS" -o json)
KEEP=$(printf '%s' "$NODES" | jq -c --argjson pods "$PODS" '
  ($pods | map({key: .name, value: .ip}) | from_entries) as $ip
  | [.items[] | {name: .metadata.name, host: .spec.hostname, addr: .spec.address, ts: (.metadata.creationTimestamp | fromdateiso8601)}
     | select(.addr == ($ip[.host] // ""))]
  | group_by(.host) | map(max_by(.ts).name)')
# every ready pod must have published its object, or the comparison cannot be trusted
if [ "$(printf '%s' "$KEEP" | jq 'length')" != "$READY" ]; then
  echo "Skipping: $(printf '%s' "$KEEP" | jq 'length') of $READY Garage pods have a GarageNode with their IP"
  exit 0
fi

STALE=$(printf '%s' "$NODES" | jq -r --argjson keep "$KEEP" --argjson now "$(date +%s)" --argjson min "$MIN_AGE" '
  .items[] | select((.metadata.name as $n | $keep | index($n) | not)
                    and ($now - (.metadata.creationTimestamp | fromdateiso8601) > $min)) | .metadata.name')
if [ -z "$STALE" ]; then
  echo "No stale GarageNode objects ($READY kept)"
  exit 0
fi
for NAME in $STALE; do
  echo "Deleting stale GarageNode $NAME"
  kubectl delete garagenodes.deuxfleurs.fr "$NAME" -n "$NS"
done
echo "Deleted $(printf '%s\n' "$STALE" | wc -l) stale GarageNode objects, kept $READY"
