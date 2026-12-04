# talos-runner-vm on KubeVirt

A single-node Talos cluster managed by Omni (SaaS), intended as the mirror runner that pushes to zot (issue #1868): 2 vCPU, 5 GiB,
a 50Gi `lvm-fast` block disk, UEFI, pod network with no ingress and no Service.

## Bring-up

1. In Omni, download the installation media for a machine (SideroLink kernel args, `qemu-guest-agent` extension, raw disk image). The URL
   embeds the join token, so it is never stored in Git.
2. Flux creates the namespace, the VM and an empty DataVolume that waits for an upload (`kubectl -n talos-runner-vm get dv`).
3. Upload the image: `virtctl image-upload dv talos-runner-vm-rootdisk -n talos-runner-vm --image-path <file> --no-create --insecure`.
   The VM starts once the DataVolume is ready and the machine registers in Omni.

## Things to know

- **Node selection:** pinned to `kubevirt.io/schedulable` nodes. `lvm-fast` ties the disk to the node it was first scheduled on, so the VM cannot migrate.
- **Machine identity:** `firmware.uuid` is fixed so Omni sees the same machine after the VM is recreated.
- **Egress:** open to `world` at the pod level. The Talos cluster inside the VM runs Cilium with a `toFQDNs` allowlist, because the guest bypasses kube-dns.
  The namespace is exempt from the `deny-world-egress` Kyverno policy and from the Polaris `worldEgressNetworkPolicy` check.
- **Recreate:** delete the DataVolume and PVC (Elevate page) and upload the image again.
