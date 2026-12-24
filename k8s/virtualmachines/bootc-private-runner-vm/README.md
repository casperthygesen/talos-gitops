# bootc-private-runner-vm on KubeVirt

The privileged runner VM of the private runner pool: a [github-runner-bootc](https://github.com/casperthygesen/github-runner-bootc) host with 2 ephemeral runner
instances for the private repository `casperthygesen/secretcustomer-platform-gitops`. Disk, image, size, egress and bring-up are those of `../bootc-build-runner-vm/`, with these differences:

- The labels are in `runner-labels`, applied at every boot: `private-runners` (the pool that any runner of the repository may join), `privileged`
  (jobs that need root or Docker ask for it too) and `private-build`. The runners do not carry a GitHub-hosted label: GitHub may give such a job to a hosted runner,
  which a private repository pays for.
- The App of `github-app-auth` must be installed on the repository.
- The egress allowlist also has the Flux webhook of the repository's staging cluster and the .NET hosts (NuGet and the runtime downloads).
- The Update VMs page can only restart it: the guest has no poller and no token, so the page shows it as not responding and its Update button does nothing.

A job is root on the host, so it can read what the VM holds: the private key of the App, which the other runners share, and the zot client certificate of
the identity `build`, which writes `buildcache/**` and `pr/**`. Whoever can run a job in that repository is trusted like a committer of this one.

The disks are fixed at the start of the VM, so a renewed certificate needs a restart (alert `PrivateRunnerVMCertificateStale`), which kills a running job:
the Restart button of the Update VMs page or `virtctl -n arc-runners-system restart bootc-private-b-runner-vm`.

The VM is replaced through Git: change the letter in its name (`-b-`, the alert `RunnerVMImageNotVerified` matches `bootc-.*-runner-vm`) in `virtualmachine.yaml`, in `k8s/apps/vm-restart-system/` (`deployment.yaml`, `rbac.yaml`), in
the alert `PrivateRunnerVMCertificateStale` and above. Flux creates the new VM on a fresh disk and deletes the old one with its disk, which kills a running job.

Logs:
`kubectl -n arc-runners-system logs -l kubevirt.io/vm=bootc-private-runner-vm -c guest-console-log`.
