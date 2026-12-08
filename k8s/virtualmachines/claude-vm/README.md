# claude-vm on KubeVirt

[claude-vm-bootc](https://github.com/casperthygesen/homeserver-bootc) (docs/claude-vm) as a KubeVirt VM: 2 vCPU, 8 GiB, a 60Gi `lvm-fast` root disk and a 50Gi `lvm-fast` workspace disk,
UEFI, pod network with an SSH LoadBalancer at 192.168.1.246.

## Bring-up order

1. Run the homeserver-bootc workflow "Publish claude-vm containerDisk" (input `tag`). The `claude-vm-containerdisk` package is public today;
   the `ghcr-pull-cdi` Secret keeps the import working if it goes private.
2. Flux then installs the operators (`gitops-infra-kubevirt`), the `KubeVirt` and `CDI` resources (`gitops-infra-post`) and this VM
   (`gitops-virtualmachines`). CDI imports the disk once; `kubectl -n claude-vm-system get dv,vm,vmi` shows progress.
3. First-boot setup over SSH (signing key for `claude`, Claude login for each agent user; the GitHub App is seeded by cloud-init, see below): see "First-boot setup" in the homeserver-bootc docs.

## Things to know

- **Node selection:** the VM is pinned to the nodes KubeVirt labels `kubevirt.io/schedulable` (the ones with `/dev/kvm`).
  `lvm-fast` ties the disk to the node it was first scheduled on.
- **Images by digest:** the `require-image-digest` policy denies tag-only images, so `k8s/infra/kubevirt/kustomization.yaml` pins every image the
  operators start. Renovate bumps those pins together with `versions.env` (one `kubevirt` and one `cdi` PR), and the "Update KubeVirt operators"
  workflow regenerates the vendored manifests on that PR. `scripts/ci/update-kubevirt-operators.sh` fails if the pins and `versions.env` disagree.
- **GitHub App:** the VM acts as the same GitHub App as the claude pod. `externalsecret.yaml` copies `claude-github-app` from `secret-store-system` into a cloud-init
  user data Secret (through the `secret-store-claude-vm-system` store, which can read only that Secret, `ghcr-pull` and the VM's poll token), and the first boot runs `claude-vm-seed-github-app` for both agent users (`claude` and `claude-rc-personal`) and enables `claude-remote-control-rc-personal`.
  cloud-init runs that once per rootdisk (the NoCloud instance-id is the VM's fixed firmware UUID), so a changed `runcmd` reaches only a re-imported disk.
  The disk image must contain cloud-init. The Claude login and the signing key (`claude-vm-signing-key`) are done by hand over SSH.
- **Egress:** open to `world` at the pod level, because the VM's own egress gateway enforces the host allowlist. The `claude-vm` and `homeserver-vm`
  namespaces are exempt from the `deny-world-egress` Kyverno policy (`k8s/infra/image-policies/`); every other namespace is still checked.
- **Update VMs button:** the poller is the one in `k8s/virtualmachines/vm-upgrade-poll/` (a ConfigMap attached as a disk with this VM's `vm-upgrade-poll.conf`), which the cloud-init `bootcmd` installs on every boot; it disables the image's `claude-vm-upgrade-poll.timer`. It polls `vm-upgrade.portableinfo.cloud` (the MetalLB address 192.168.1.244); the VM sends its `X-Upgrade-Token`, which the cloud-init `bootcmd` writes to `/run/vmupgrade/token` on every boot (Secret `claude-vm-cloud-init`), so a rotated token needs a restart.
