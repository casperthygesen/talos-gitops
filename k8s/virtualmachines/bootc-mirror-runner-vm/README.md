# bootc-mirror-runner-vm on KubeVirt

The second mirror runner (issue #1868): a [github-runner-bootc](https://github.com/casperthygesen/github-runner-bootc) host with 3 ephemeral runner
instances that carries the label `arc-mirror`, like the Talos VM runner (`talos-runner-vm/`). Either one takes a mirror job; one VM down leaves one runner.
2 vCPU, 4 GiB, an 80Gi `lvm-fast` filesystem volume (the CDI importer cannot open a raw block volume here), UEFI, pod network with no ingress, in `arc-runners-system` with the ARC runners, on a
different node than `talos-runner-vm` (pod anti-affinity).

## Bring-up

1. The GitHub App values are the Secret `github-app-auth` (`k8s/apps/arc-runner/github-app-auth.enc.yaml`), the GitHub App that every ARC scale set uses. The VM is in the same namespace, so it attaches the Secret
   as a read-only disk (a `secret` volume with a serial) and cloud-init reads `github_app_id`, `github_app_installation_id` and `github_app_private_key`
   from it; nothing is copied or removed afterwards. The App has to be installed on `casperthygesen/talos-gitops` with repository administration
   (runners of a repository scope), and the Secret's installation id has to be the one of that installation: it can differ from the one for
   `github-runner-bootc` (Settings, Applications, the App, Configure).
2. Flux creates the VM. CDI imports the containerDisk `ghcr.io/casperthygesen/github-runner-bootc/containerdisk:latest` (built by `publish-containerdisk.yaml`
   there; it has to exist first) into the volume.
3. At the first boot cloud-init (the user data in `virtualmachine.yaml`) stores the App with `github-runner-seed-app`, copies the CA of zot's
   certificate and starts the instances. The runners appear in GitHub under the label `arc-mirror`.

## What the guest needs

- **zot** at `192.168.1.240:5000`, by address, with the CA of its certificate: the ConfigMap `portableinfo-internal-ca-bundle` is attached as a disk (kept
  current by trust-manager), cloud-init copies it to `/etc/github-runner/zot-ca.crt` and a drop-in mounts it into the runner container, where `RUNNER_UPDATE_CA_CERTS=1` adds it to the trust store for skopeo and the Go tools. The Secret `zot-client-mirror` (cert-manager, ClusterIssuer `zot-client`, CN `mirror`, valid one year, renewed 30 days before) is attached as a disk. The `bootcmd` of the cloud-init user data copies it to `/etc/github-runner/zot-client` and writes a drop-in that mounts it into the runner container under `/etc/containers/certs.d/192.168.1.240:5000/`, where skopeo presents it as zot's identity `mirror`. It runs on every boot (`write_files` and `runcmd` run once per instance, and KubeVirt keeps the instance id of a VM), so restarting the VM picks up a new or renewed certificate; the alert `MirrorRunnerVMCertificateStale` fires while the VM is older than its certificate. The key file is world-readable inside the guest because the runner container's user is not fixed.
- **Runner image.** The runners use `github-actions-runner` (the `ci` target of `images/github-actions-runner`: skopeo, jq, PyYAML, cosign and the tools of `mise.toml`), the image of the Talos VM runner's pool, so the mirror jobs install nothing (`.github/actions/mirror-tools` finds the tools and does nothing).
  `runner-site.conf` is the drop-in with the `Image=`, the ConfigMap `bootc-mirror-runner-site` attached as a disk and copied into the guest on every boot. Renovate bumps its tag. The image comes from zot by address, like the other bootc VMs: the host does not check signatures, so zot's verified, scanned and signed copy is the only source.
  The drop-in is read at boot, so a running VM keeps its image and keeps taking jobs (including the copy and the signer) while a new tag is mirrored; a reboot before zot holds the new tag leaves the runners down until it does (return the pin to the previous tag).
  The cloud-init copies zot's CA to `/etc/containers/certs.d/192.168.1.240:5000/ca.crt` for the host's pull.
- **Signature check (warning only).** The host's podman policy accepts any image, and `containers/image` cannot read the cosign 3 bundles (OCI referrers) the mirror-signer writes, so `sigstoreSigned` in `policy.json` does not work (the cluster's Talos reads the bundles with its own verifier).
  The shared kit `../bootc-runner-site/` has `verify-runner-image.sh`, `verify.conf` (the pinned image that carries cosign: `mirror-signer`) and `images.pub` (a copy of `cosign/images.pub`, keep it in step). The cloud-init here copies them and writes a drop-in of `github-runner-image-load.service` that runs the script before the loader pulls.
  It runs `cosign verify --key images.pub --insecure-ignore-tlog` on the digest of the `Image=` and, with `VERIFY_MODE=warn`, only logs a failure (`journalctl -u github-runner-image-load`, and the serial console): this VM signs the lists and fills zot, so a refusal here would lock the pool (issue #2751).
  The other bootc VMs run the same script with `VERIFY_MODE=enforce` from `boot.sh`, so the loader fails there on an unsigned image (issue #2754). `verify.conf` is bumped by hand for now.
  The VM's readiness probe (a guest-agent `exec` of `cat /run/verify-runner-image-ok`) tells Kubernetes whether the check passed: the script creates that marker (labelled `virt_qemu_ga_exec_t`, which the guest agent's domain needs to read it) only on success and removes it at every run. A failed check, in warn or enforce mode, shows as the VM condition `Ready=False`
  (kube-state-metrics exports it), and the alert `RunnerVMImageNotVerified` fires after 15 minutes. The probe does not change what the VM does. The same probe is on the other bootc runner VMs.
- **Update VMs button:** the cloud-init `bootcmd` copies the shared poller of `../vm-upgrade-poll/` and this VM's `vm-upgrade-poll.conf` (one ConfigMap attached as a disk) into the guest on every boot and enables
  `vm-upgrade-poll.timer`, so a restart of the VM picks up a changed poller. The poller reads the deployments with `rpm-ostree status`, because `bootc status` runs `mount`, which SELinux denies under the unit's `NoNewPrivileges`.
  Every minute it reports the booted and staged deployment to the page (`agents-helpers-system/vm-upgrade`, 192.168.1.244, plain HTTP) and
  claims; a click starts the image's `github-runner-update.service`, which waits for the running jobs, stages the update and reboots. The token
  (`bootc-mirror-runner-vm-upgrade-token`) is in the cloud-init Secret `bootc-mirror-runner-vm-cloud-init`, whose `bootcmd` writes it to `/run/vmupgrade/token` on every boot, so rotating it needs a restart. The image also updates itself nightly at 03:00.
- **Egress** is the name allowlist of `networkpolicy.yaml`, enforced by the host's Cilium (DNS from the LAN router through Cilium's DNS proxy, as in
  `talos-runner-vm/`). It lists the registries, GitHub, the tool hosts of the mirror workflows, the Ubuntu package hosts, and NTP to Cloudflare's two fixed addresses by CIDR (the cloud-init `bootcmd` points chronyd at them).

## Capacity

Three instances (`--instances 3` in the cloud-init) run three jobs at once. The VM's CPU use is low (about 0.1 cores, 0.2-0.26 during a job), so the limit is the number of instances, not the CPU. Each instance may use about 20 GiB of the 80Gi disk
for its jobs; the mirror jobs stream their blobs and stay far below that. The seed runs once per instance of the VM, so a VM that exists already keeps its instances until it is recreated (below) or `github-runner-seed-app ... --instances 3` is run in the guest.
A changed `cores` or `memory`, and the new disk of `runner-site.conf`, take effect at the next restart of the VM.

## Recreate

Delete the DataVolume and PVC: KubeVirt creates them again and CDI imports a fresh disk, which seeds again at its first boot. Remove the old runners
in GitHub if they are still listed.

## Not verified

The VM boots from the imported containerDisk, the user data seeds the runner, and it takes `arc-mirror` jobs next to the Talos VM runner.
No mirror job has completed on it yet, so the CA mount, the zot client certificate and the tool installs are unverified. The first boot's serial log is `kubectl -n arc-runners-system logs -l kubevirt.io/vm=bootc-mirror-runner-vm -c guest-console-log`.
