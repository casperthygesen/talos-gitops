# talos-runner-vm on KubeVirt

A single-node Talos cluster managed by Omni (SaaS), intended as the mirror runner that pushes to zot (issue #1868): 2 vCPU, 5 GiB,
a 50Gi `lvm-fast` disk (a filesystem volume, like claude-vm: the CDI importer cannot open a raw block volume here), UEFI, pod network with no ingress and no Service.

## Bring-up

1. The disk is the Image Factory `nocloud` image of a schematic with the `siderolabs/qemu-guest-agent` extension (`virtualmachine.yaml`). A new schematic: `POST https://factory.talos.dev/schematics` with the schematic YAML returns its ID. Keep the Talos version in step with the one Omni installs for the cluster.
2. Create the Secret `talos-runner-vm-join-config` in the `secret-store` namespace (see "Join token" below). It holds the join token, so it never goes into Git.
3. Flux creates the VM. CDI imports the disk, the guest reads the join config from cloud-init and the machine registers in Omni.

## Join token

The guest joins Omni with a Machine Join Config, passed as cloud-init user data from Secret `talos-runner-vm-join-config` (an ExternalSecret copies it from
`secret-store`). It is read on the first boot of a fresh disk only: a machine that already registered in Omni does not need it again, but a recreated disk does.

Create or replace it:

1. In Omni, **Machine Management, Join Tokens**: create a token for this VM (and revoke the old one if it was exposed).
2. On the **Home** page, click **Download Machine Join Config**. It saves `machine-config.yaml` (a `SideroLinkConfig` with the account's `siderolink` host and the token).
   **Enable the gRPC tunnel:** append `&grpc_tunnel=true` to the end of the `apiUrl:` line (what `omnictl jointoken machine-config --use-grpc-tunnel` generates).
   The network policy allows only the SideroLink hostname on TCP 443, and without the tunnel the guest needs UDP to WireGuard peer addresses that the policy does not allow.
3. Load it, then delete the local file:

   ```sh
   kubectl -n secret-store create secret generic talos-runner-vm-join-config --from-file=machine-config.yaml=machine-config.yaml \
     --dry-run=client -o yaml | kubectl apply -f -
   ```

4. Make External Secrets copy it now (otherwise within the hour):
   `kubectl -n talos-runner-vm annotate externalsecret talos-runner-vm-join-config force-sync=$(date +%s) --overwrite`
5. The new token only takes effect on a fresh boot of the VM with a new disk: delete the DataVolume and PVC (see "Recreate"), and remove the old machine in Omni if it is still listed.

Cluster recreated from the Omni cluster template: the machine stays in Omni, so only the cluster is recreated there and no new token is needed.

## The Omni cluster

In Omni, create a cluster with the machine as its only control plane node (no workers), Talos `1.14.6`, and these cluster patches: `patches/11-zot-mirrors.yaml`
(registry mirrors and the CA for zot, as on the homelab nodes) and `patches/23-mirror-runner-single-node.yaml` (own pod and service ranges). Omni schedules workloads on the control plane of a cluster without workers by itself.

## Looking at the guest

Talos has no shell and no SSH. Its boot log is on the serial console: `kubectl -n talos-runner-vm logs -l kubevirt.io/vm=talos-runner-vm -c guest-console-log --tail=100`.
After the machine has joined, Omni (Machines, the machine) is the supported way in.

## Things to know

- **Node selection:** pinned to `kubevirt.io/schedulable` nodes. `lvm-fast` ties the disk to the node it was first scheduled on, so the VM cannot migrate.
- **Machine identity:** `firmware.uuid` is fixed so Omni can recognise the machine after the VM is recreated.
- **Egress:** an allowlist by name on the VM pod (`networkpolicy.yaml`), enforced by the host's Cilium, so the namespace needs no `deny-world-egress` or Polaris exemption.
  The guest asks the LAN router for DNS (`dnsPolicy: None`) and the policy sends that DNS through Cilium's DNS proxy, which is how `toFQDNs` learns addresses; a guest on the kube-dns ClusterIP gets no answers.
  The SideroLink host of the Omni account is the one name allowed for the Omni connection; a name that is missing shows up as a machine that never registers.
- **Recreate:** delete the DataVolume and PVC (Elevate page); the VM recreates the DataVolume from its template and CDI imports the image again. A change to the DataVolume template does not reach an existing DataVolume, so delete it too.
