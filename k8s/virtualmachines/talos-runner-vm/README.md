# talos-runner-vm on KubeVirt

A single-node Talos cluster managed by Omni (SaaS), intended as the mirror runner that pushes to zot (issue #1868): 2 vCPU, 5 GiB,
a 50Gi `lvm-fast` block disk, UEFI, pod network with no ingress and no Service.

## Bring-up

1. The disk is the Image Factory `nocloud` image of a schematic with the `siderolabs/qemu-guest-agent` extension (`virtualmachine.yaml`). A new schematic: `POST https://factory.talos.dev/schematics` with the schematic YAML returns its ID. Keep the Talos version in step with the one Omni installs for the cluster.
2. Download the Machine Join Config with `omnictl jointoken machine-config` and store it as Secret `talos-runner-vm-join-config` (key `machine-config.yaml`)
   in the `secret-store` namespace. It holds the join token, so it never goes into Git.
3. Flux creates the VM. CDI imports the disk, the guest reads the join config from cloud-init and the machine registers in Omni.

## Things to know

- **Node selection:** pinned to `kubevirt.io/schedulable` nodes. `lvm-fast` ties the disk to the node it was first scheduled on, so the VM cannot migrate.
- **Machine identity:** `firmware.uuid` is fixed so Omni can recognise the machine after the VM is recreated.
- **Egress:** an allowlist by name on the VM pod (`networkpolicy.yaml`), enforced by the host's Cilium, so the namespace needs no `deny-world-egress` or Polaris exemption.
  The guest asks the LAN router for DNS (`dnsPolicy: None`) and the policy sends that DNS through Cilium's DNS proxy, which is how `toFQDNs` learns addresses; a guest on the kube-dns ClusterIP gets no answers.
  The SideroLink host of the Omni account is the one name allowed for the Omni connection; a name that is missing shows up as a machine that never registers.
- **Recreate:** delete the DataVolume and PVC (Elevate page); CDI imports the image again.
