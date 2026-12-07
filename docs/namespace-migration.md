# Namespace rename: `-system` everywhere

Every namespace we own ends in `-system`. Eight were renamed:

| Old | New | State |
|---|---|---|
| `secret-store` | `secret-store-system` | generated Secrets: copied |
| `shelly-mqtt` | `shelly-mqtt-system` | the CA and the device client certificate: copied, so the Shelly devices keep working |
| `claude-vm` | `claude-vm-system` | `claude-vm-workspace-disk` (50Gi): **not migrated**, a new empty disk (the old one stays in `claude-vm` until you delete that namespace) |
| `homeserver-vm` | `homeserver-vm-system` | `homeserver-vm-home-disk` (10Gi): **not migrated**, a new empty disk (the old one stays in `homeserver-vm` until you delete that namespace) |
| `harper-pad` | `harper-pad-system` | none: "every device holds a full copy and Sync all repopulates an empty server" |
| `dns-spike` | `dns-spike-system` | none (disabled test VM) |

Workload, VM, store and token names (`claude-vm`, `homeserver-vm-upgrade-token`, `harper-pad-db`, ...) are unchanged on purpose.

Everything is done through Flux, in order, in two pull requests. No `kubectl` copy steps.

## 1. Seed (merge first): `k8s/infra/migration-seed/`

Reconciled by `gitops-infra-migration-seed` (`prune: true` is safe: the copied Secrets are orphaned and the namespaces and DataVolumes are `prune: disabled`) while the old namespaces still run:

- The new namespaces `secret-store-system`, `shelly-mqtt-system`, `claude-vm-system`, `homeserver-vm-system` are created with `kustomize.toolkit.fluxcd.io/prune: disabled`.
- **Secrets:** temporary `ClusterSecretStore`s `migrate-from-secret-store` and `migrate-from-shelly-mqtt` (read-only, `get` on the named Secrets, usable only from the new namespace) and one `ExternalSecret` per Secret with `refreshPolicy: CreatedOnce`, `creationPolicy: Orphan`. They copy the 15 generated Secrets (including the hand-made `talos-runner-vm-join-config`), `shelly-mqtt-ca` and `mqtt-client-shelly-ht` under the same names. The two Shelly Secrets carry the cert-manager issuer annotations so that cert-manager adopts them instead of issuing a new CA: the devices hold the CA and a client certificate they cannot renew remotely.
- **Disks:** CDI `DataVolume` clones of the two persistent disks into the new namespaces. `claude-vm` and `homeserver-vm` are set to `runStrategy: Halted` in the same change, because the source PVC must be free. **The VMs are down from this merge until the cutover.**
- Temporary Cilium policies (`networkpolicy.yaml`) let the old and new VM namespaces and the CDI controller reach each other: Cilium enforces default deny everywhere, so the clone transfer would otherwise be blocked.
- The old namespaces and the two old PVCs are annotated `prune: disabled`, so the cutover cannot delete them.

Before merging the cutover, check from the cluster that everything arrived:

```sh
kubectl -n secret-store-system get secret                       # the 15 Secrets
kubectl -n shelly-mqtt-system get secret shelly-mqtt-ca mqtt-client-shelly-ht
kubectl get dv -A                                               # both Succeeded
# the CA must be identical in the old and the new namespace
for n in shelly-mqtt shelly-mqtt-system; do kubectl -n $n get secret shelly-mqtt-ca -o jsonpath='{.data.ca\.crt}' | base64 -d | openssl x509 -noout -fingerprint -sha256; done
```

If a clone stays pending, look at `kubectl -n <old> get pods` for the cloner pod and the Cilium policies of the old VM namespaces (they default-deny; the CDI upload proxy lives in `cdi`).

## 2. Cutover (the second PR, retargeted onto `main` after the seed merges)

- Renames the namespaces in all manifests. The new namespaces keep `prune: disabled` and are now owned by their final Kustomizations (Flux hands over ownership on the next apply).
- The two disk PVCs are plain PVCs in Git again, in the new namespaces, empty: the CDI clones were dropped (a CDI clone of a Block PVC on `lvm-fast` fails with `Permission denied` unless containerd has `device_ownership_from_security_context`, see `patches/homelab/cluster/cri-device-ownership.yaml`). Before this merge, suspend the seed Kustomization and delete the two stuck `DataVolume`s by hand (see below). Both VMs are `Always` again.
- The seed directory keeps only the temporary stores, ExternalSecrets, RBAC and policies; nothing is deleted yet.
- **KubeVirt and CDI keep their namespaces (`kubevirt`, `cdi`) for now.** Moving the operators means two installs that share cluster-scoped CRDs, ClusterRoles and webhooks, and the old operator's uninstall deletes the CRDs, which deletes every VirtualMachine and DataVolume object. That needs its own staged, rehearsed change (kind first) and is not part of this migration.
- `harper-pad-system` starts with an empty database; the devices repopulate it with "Sync all".

## 3. Cleanup (a third, later PR)

After the VMs, the Shelly devices and the secrets are verified:

- Delete `k8s/clusters/homelab/gitops-infra-migration-seed.yaml`, its entry in `kustomization.yaml` and `k8s/infra/migration-seed/`. With `prune: true` Flux removes the temporary stores, RBAC and ExternalSecrets; the copied Secrets and namespaces stay.
- Delete the old namespaces `secret-store`, `shelly-mqtt`, `claude-vm`, `homeserver-vm` by hand (they carry `prune: disabled`), and, once you no longer need the old disks, their PVCs go with them.

## Not covered

Anything outside this repo that names a namespace by hand (Cloudflare tunnel services, the VM gateways, the Omni exposer) was not searched. `docs/architecture.svg` still shows the old names.
