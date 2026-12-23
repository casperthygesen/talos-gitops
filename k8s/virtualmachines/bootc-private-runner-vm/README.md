# bootc-private-runner-vm on KubeVirt

The privileged runner VM of the label `private-build`: a [github-runner-bootc](https://github.com/casperthygesen/github-runner-bootc) host with 2 ephemeral runner
instances for one private repository. Disk, image, size, egress and bring-up are those of `../bootc-build-runner-vm/`, with these differences:

- The repository is the key `repo` of the SOPS secret `private-runner-repo` (`k8s/apps/arc-runner/`), because this repository is public. The seed reads it
  at the first boot, so a changed value needs a new VM.
- The only label besides the defaults is `private-build`. The runners do not carry a GitHub-hosted label: GitHub may give such a job to a hosted runner,
  which a private repository pays for.
- The App of `github-app-auth` must be installed on the repository.
- No Update VMs page: cloud-init is inline in `virtualmachine.yaml` and carries no token.

A job is root on the host, so the VM holds nothing but the runners of this one repository. Logs:
`kubectl -n arc-runners-system logs -l kubevirt.io/vm=bootc-private-runner-vm -c guest-console-log`.
