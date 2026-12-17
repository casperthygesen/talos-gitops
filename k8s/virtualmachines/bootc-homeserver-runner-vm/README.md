# bootc-homeserver-runner-vm on KubeVirt

The privileged runner VM of the label `bootc-homeserver` (issue #2454, one VM per runner label): a [github-runner-bootc](https://github.com/casperthygesen/github-runner-bootc) host with 1 ephemeral runner
instance for `casperthygesen/homeserver-bootc`, labels `bootc-homeserver`, `arc-homeserver-bootc-build` and `ubuntu-latest`. A job is root on the host (privileged runner container; the image has podman and buildah but no dockerd (`github-actions-runner`), and the unit's `/entrypoint` delegates the cgroup controllers to nested containers when there is no dockerd), so the
host holds nothing but its runner. 2 vCPU with a CPU request of 200m and a limit of 2 (the retired ARC set had no CPU limit and its builds burst: dnf, buildah, rechunk, so they take longer here), 8 GiB (the retired scale set had a 12 GiB limit; its peak over 14 days was 6 GiB), on any node that runs VMs, an 80Gi `lvm-fast` filesystem volume for the root disk and an 80Gi `lvm-fast` block volume for `/var/lib/github-runner` (the build wants 20 GiB free on the container storage), UEFI, pod network with no ingress, in
`arc-runners-system`.

The runner carries `arc-homeserver-bootc-build` and `ubuntu-latest`, the `runs-on` labels of the homeserver-bootc workflows. `ubuntu-latest` is shared with GitHub's hosted runners: a job with that label runs on whichever takes it first, and the repository variable `USE_VM_RUNNER=false` moves the workflows to hosted labels. The ARC scale set that carried it is retired.

## Bring-up

Like `bootc-iso-runner-vm/`: Flux creates the VM, CDI imports the containerDisk, and at the first boot cloud-init (the user data in `externalsecret.yaml`)
stores the App of `github-app-auth` with `github-runner-seed-app` (scope `repo:casperthygesen/homeserver-bootc`) and starts the instance. The App is the one of the ARC set, so it is installed on that repository already.

## Runner image and drop-in

`runner-site.conf` is the drop-in of the runner unit. It, `zot-mirror.conf` and `boot.sh` (shared, `../bootc-runner-site/boot.sh`) are the ConfigMap `bootc-homeserver-runner-site`, attached as a disk. On every boot
the cloud-init `bootcmd` runs `boot.sh`, which copies the drop-in, the CA and the client certificate of zot into the guest before
`github-runner-image-load.service` pulls the drop-in's `Image=`. The drop-in:

- `Image=` is `github-actions-runner` (the `ci` target: rootful podman and buildah, wget, make, the Docker client; no dockerd) by zot's address, pinned by tag and digest, the image the retired scale set used. The `bootc` target lacks tools the workflows use (`wget` in `create-vmdk-image.yaml`).
- `ACTIONS_RESULTS_URL` is the cluster name of the cache server, `AddHost=` maps it and zot's cluster name to their LAN addresses, and `RUNNER_COMMAND` puts `use-cache-server` in front of `run.sh`.
- `STORAGE_DRIVER`, `BUILDAH_ISOLATION` and `BUILDAH_LAYERS` are the values the retired scale set used.
- `zot-mirror.conf` makes pulls go through the zot mirrors (the origin is the fallback). The drop-in mounts it from `/run/site`, where cloud-init leaves the disk's files for the boot.
- The client certificate of the identity `build` (`zot-client-certificate.yaml`, a disk) is mounted into `certs.d` for the cluster name of zot (the mirrors) by `boot.sh`, and by the drop-in for `192.168.1.240:5000` (the layer cache of the build workflow). The disk is fixed at the start of the VM, so a renewed certificate needs a restart (alert `HomeserverRunnerVMCertificateStale`).

A KubeVirt disk is fixed when the VM starts, so a changed drop-in (a Renovate bump included) or user data takes effect at the next start of the VM,
not at a reboot of the guest.

## Caches

The retired ARC set started every build with an empty container storage and shared dnf and cross-run caches on JuiceFS (RWX). A VM mounts none of that: the container storage and the jobs' caches stay on the data disk between jobs (a single runner, so no two builds share them). `/var/lib/github-runner/<instance>/containers` is the container storage; `/var/lib/github-runner/<instance>/cache` is mounted at `/home/runner/.cache` by `runner-site.conf` (the dnf cache and release binaries of the builds, Trivy's layer cache), because the container itself is removed after every job. The cross-run cache and the dnf cache are cold until the workflows fill them there.

## OS updates

The guest reports to the Update VMs page (`k8s/apps/agents-helpers/`, name `bootc-homeserver-runner`) and runs `github-runner-update.service` when its button is
pressed, like `bootc-iso-runner-vm/`. The poller files are the shared `../vm-upgrade-poll/` plus this VM's `vm-upgrade-poll.conf`, in the ConfigMap
`bootc-homeserver-upgrade-poll`. The poll token comes from the cloud-init Secret (`externalsecret.yaml`); a rotated token needs a restart of the VM.

## Logs

There is no exec into the guest, so the runner units and `github-runner-image-load.service` log to the serial console as well as the journal:
`kubectl -n arc-runners-system logs -l kubevirt.io/vm=bootc-homeserver-runner-vm -c guest-console-log`.

## Egress

The name allowlist of `networkpolicy.yaml` is the one of the ISO VM, which holds every host of the ARC runner namespace policy (the workflows of homeserver-bootc reach Fedora, RPM Fusion, COPR, Terra and the other repositories listed there), plus zot and `gha-cache`, DNS from the LAN router and NTP. The jobs do not use the fileserver, so the VM has no rule or token for it.

## Not verified

Nothing has run on this VM yet: not a build, not the pull through the zot mirrors with the client certificate, not the cgroup delegation for `buildah` with `BUILDAH_ISOLATION=chroot`, and not the size (2 vCPU, 8 GiB, 80 GiB) against a real build.
