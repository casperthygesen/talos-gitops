# Namespace rename: `-system` everywhere

Every namespace we own ends in `-system`. These six were renamed, in Git only so far:

| Old | New | State that must be carried over |
|---|---|---|
| `secret-store` | `secret-store-system` | the generated Secrets (a PushSecret with `IfNotExists` would **generate new values**) |
| `harper-pad` | `harper-pad-system` | the CloudNativePG database `harper-pad-db` |
| `claude-vm` | `claude-vm-system` | PVC `claude-vm-workspace-disk` (50Gi, block) and the root disk |
| `homeserver-vm` | `homeserver-vm-system` | its PVCs and root disk |
| `shelly-mqtt` | `shelly-mqtt-system` | the Secrets `shelly-mqtt-ca` (the CA key) and `mqtt-client-shelly-ht` (the device client certificate): copy them so the CA does **not** change and the Shelly devices keep working |
| `dns-spike` | `dns-spike-system` | none (disabled test VM) |

Not renamed: `cdi` and `kubevirt` come from the upstream operator manifests, which hard-code them. Workload, VM, store and token names (`claude-vm`, `homeserver-vm-upgrade-token`, `harper-pad-db`, ...) are unchanged on purpose.

## Why this is not just a merge

Flux prunes what leaves Git. The old namespaces' objects disappear, and the StorageClasses use `reclaimPolicy: Delete`, so deleting a PVC deletes its disk. Do these steps **before** merging.

1. **Keep the volumes.** For every PV behind a PVC in `harper-pad`, `claude-vm`, `homeserver-vm`:
   `kubectl patch pv <pv> -p '{"spec":{"persistentVolumeReclaimPolicy":"Retain"}}'`
2. **Copy the generated Secrets** (new values would break the Dependency-Track KEK, the Garage and JuiceFS keys):
   ```sh
   kubectl create namespace secret-store-system
   for s in $(kubectl -n secret-store get secret -o name); do
     kubectl -n secret-store get "$s" -o json \
       | jq 'del(.metadata.uid,.metadata.resourceVersion,.metadata.creationTimestamp,.metadata.ownerReferences,.metadata.managedFields) | .metadata.namespace="secret-store-system"' \
       | kubectl apply -f -
   done
   ```
   Includes the hand-made `talos-runner-vm-join-config`. Check `kubectl -n secret-store-system get secret` against the old list.
   **Shelly CA (must stay the same).** The devices hold the CA (`ca.crt`) and a client certificate signed by it, and cannot be updated remotely. Copy the two Secrets, with their annotations, before the new namespace reconciles; cert-manager then adopts them instead of issuing a new CA:
   ```sh
   kubectl create namespace shelly-mqtt-system
   for s in shelly-mqtt-ca mqtt-client-shelly-ht; do
     kubectl -n shelly-mqtt get secret "$s" -o json \
       | jq 'del(.metadata.uid,.metadata.resourceVersion,.metadata.creationTimestamp,.metadata.ownerReferences,.metadata.managedFields) | .metadata.namespace="shelly-mqtt-system"' \
       | kubectl apply -f -
   done
   ```
   Afterwards the CA fingerprint must be identical in both: `kubectl -n <ns> get secret shelly-mqtt-ca -o jsonpath='{.data.ca\.crt}' | base64 -d | openssl x509 -noout -fingerprint -sha256`. The `mosquitto-server` certificate is re-issued by the same CA with the same IP SAN (`192.168.1.241`) that the devices connect to, so they need no change. Do not delete `shelly-mqtt-ca` in the new namespace: that would make cert-manager create a new CA.
3. **Stop the old namespaces being pruned until the data is moved:**
   `kubectl annotate ns harper-pad claude-vm homeserver-vm kustomize.toolkit.fluxcd.io/prune=disabled`
   (the objects inside are still pruned; the volumes survive through step 1).
4. **Merge**, let Flux reconcile `gitops-infra-secret-store` first, then the rest.
5. **Move the data into the new namespaces:**
   - `harper-pad-db`: `kubectl -n harper-pad exec harper-pad-db-1 -c postgres -- pg_dump -Fc harper > dump` before the merge, and `pg_restore` into the new cluster after it is Ready (run the admin once so the roles and migrations exist).
   - VM disks: stop the VM, then clone each PVC with CDI (`DataVolume` with `spec.source.pvc: {namespace: claude-vm, name: claude-vm-workspace-disk}`) into the new namespace, then start the VM. Or bind the retained PV to a new PVC.
6. **Verify**, then delete the old namespaces and the retained PVs.

## Check afterwards

- `kubectl get externalsecret -A` all Ready (the stores are now `secret-store-<namespace>`).
- `kubectl get clustersecretstore` all Valid.
- Cilium policies that name a namespace (Traefik to harper-pad, claude-system to the VMs, Prometheus, KubeVirt) now select the new names; check `hubble observe --verdict DROPPED`.
- The Shelly devices still connect and the `ca.crt` fingerprint is unchanged (see the Shelly step above).
- Outside this repo: anything that names a namespace by hand (Cloudflare tunnel services, the VM gateways, the Omni exposer) was not searched.
- `docs/architecture.svg` still shows the old names.
