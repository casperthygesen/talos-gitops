# talos-runner-vm on KubeVirt

A single-node Talos cluster managed by Omni (SaaS), intended as the mirror runner that pushes to zot (issue #1868): 2 vCPU, 5 GiB,
a 50Gi `lvm-fast` block disk, UEFI, pod network with no ingress and no Service.

## Bring-up

1. Create an Image Factory schematic with the `siderolabs/qemu-guest-agent` extension and put its ID and the Talos version in the DataVolume URL in `virtualmachine.yaml`.
2. Download the Machine Join Config with `omnictl jointoken machine-config` and store it as Secret `talos-runner-vm-join-config` (key `machine-config.yaml`)
   in the `secret-store` namespace. It holds the join token, so it never goes into Git.
3. Flux creates the VM. CDI imports the disk, the guest reads the join config from cloud-init and the machine registers in Omni.

## Things to know

- **Node selection:** pinned to `kubevirt.io/schedulable` nodes. `lvm-fast` ties the disk to the node it was first scheduled on, so the VM cannot migrate.
- **Machine identity:** `firmware.uuid` is fixed so Omni can recognise the machine after the VM is recreated.
- **Egress:** open to `world` at the pod level. The Talos cluster inside the VM runs Cilium with a `toFQDNs` allowlist, because the guest bypasses kube-dns.
  The namespace is exempt from the `deny-world-egress` Kyverno policy and from the Polaris `worldEgressNetworkPolicy` check.
- **Recreate:** delete the DataVolume and PVC (Elevate page); CDI imports the image again.
