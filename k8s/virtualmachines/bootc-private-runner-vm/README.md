# bootc-private-runner-vm on KubeVirt

The privileged runner VM of the label `private-build`: a [github-runner-bootc](https://github.com/casperthygesen/github-runner-bootc) host with 2 ephemeral runner
instances for the private repository `casperthygesen/secretcustomer-platform-gitops`. Disk, image, size, egress and bring-up are those of `../bootc-build-runner-vm/`, with these differences:

- The only label besides the defaults is `private-build`. The runners do not carry a GitHub-hosted label: GitHub may give such a job to a hosted runner,
  which a private repository pays for.
- The App of `github-app-auth` must be installed on the repository.
- No Update VMs page: cloud-init is inline in `virtualmachine.yaml` and carries no token.

A job is root on the host, so the VM holds nothing but the runners of this one repository. Logs:
`kubectl -n arc-runners-system logs -l kubevirt.io/vm=bootc-private-runner-vm -c guest-console-log`.
