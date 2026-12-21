# bootc-iso-runner-vm on KubeVirt

The privileged runner VM of the label `bootc-iso` (issue #2454, one VM per runner label): a [github-runner-bootc](https://github.com/casperthygesen/github-runner-bootc) host with 1 ephemeral runner
instances for `casperthygesen/github-runner-bootc`, label `bootc-iso`. A job is root on the host (privileged runner container; the image is the podman one (`github-actions-runner-bootc`), and the unit's `/entrypoint` delegates the cgroup controllers to nested containers when there is no dockerd), so the
host holds nothing but its runners. 2 vCPU, 8 GiB (the ISO set has a 12 GiB limit; its peak over 14 days was 6 GiB), on any node that runs VMs, an 80Gi `lvm-fast` filesystem volume, UEFI, pod network with no ingress, in
`arc-runners-system`.

## Bring-up

Like `bootc-mirror-runner-vm/` (its README has the GitHub App requirements): Flux creates the VM, CDI imports the containerDisk, and at the first
boot cloud-init (the user data in `virtualmachine.yaml`) stores the App of `github-app-auth` with `github-runner-seed-app` and starts the instances.
The runner carries the labels `bootc-iso` and `arc-github-runner-bootc-iso`, the `runs-on` label of the ISO workflows of github-runner-bootc, so the workflows do not change.

## Runner image and drop-in

`runner-site.conf` is the drop-in of the runner unit. It and `boot.sh` (shared, `../bootc-runner-site/boot.sh`) are the ConfigMap `bootc-iso-runner-site`, attached as a disk. On every boot
the cloud-init `bootcmd` runs `boot.sh`, which copies the drop-in and the CA of zot's certificate into the guest before
`github-runner-image-load.service` pulls the drop-in's `Image=`. The steps are a script on the disk because KubeVirt limits the user data to
2048 bytes. The drop-in:

- `Image=` is `github-actions-runner-docker` (the `ci` target plus the Docker daemon) by zot's address, pinned by tag and digest. Renovate bumps it
  and its tag in `.github/mirror/mirrored-images.yaml` together; zot only has what the mirror list copies.
- `ACTIONS_RESULTS_URL` is `gha-cache-lb` (192.168.1.250), and `RUNNER_COMMAND` puts `use-cache-server` in front of `run.sh`.
- `AddHost=` maps the cluster names of zot and the cache server to their LAN addresses (the VM cannot resolve cluster names), so the workflows run
  unchanged; `BUILDKIT_HOST_NETWORK=true` makes `setup-buildx` run BuildKit on the runner container's network, so it sees those entries. The client
  certificate of the identity `build` (`zot-client-certificate.yaml`, a disk, copied by `boot.sh`) is mounted at
  `/etc/containers/certs.d/zot.registry-system.svc.cluster.local:5000/`, where BuildKit presents it.
  The disk is fixed at the start of the VM, so a renewed certificate needs a restart (alert `ISORunnerVMCertificateStale`).
- The CA is mounted into the runner container, where `RUNNER_UPDATE_CA_CERTS=1` adds it to the trust store.

A KubeVirt disk is fixed when the VM starts, so a changed drop-in (a Renovate bump included) or user data takes effect at the next start of the VM,
not at a reboot of the guest.

## OS updates

The guest reports to the Update VMs page (`k8s/apps/agents-helpers/`, name `bootc-iso-runner`) and runs `github-runner-update.service` when its button is
pressed, like `bootc-mirror-runner-vm/`. The poller files are the shared `../vm-upgrade-poll/` plus this VM's `vm-upgrade-poll.conf`, in the ConfigMap
`bootc-iso-upgrade-poll` (the kustomization renames the shared one, because the mirror VM merges its own settings into a ConfigMap of the same name in
this namespace). The poll token comes from the cloud-init Secret (`externalsecret.yaml`); a rotated token needs a restart of the VM. Egress to the page is
a rule in `networkpolicy.yaml`.

## Uploads to the fileserver

The ISO job builds and uploads in one job, so the guest holds `FILESERVER_TOKEN` (every job on this runner can read it; the repository is
public, so keep write access and the `file-upload` environment gate as for any runner of this repository). The cloud-init bootcmd writes it to
`/etc/github-runner/fileserver.env` from the cluster store (`externalsecret.yaml`, key `fileserver-upload-token`), read by the drop-in. The
guest dials `fileserver-upload-lb` 192.168.1.251:8082 (`k8s/apps/fileserver/service.yaml`), which Cilium translates to the pod; the egress rule is in
`networkpolicy.yaml`. The token is rotated every 30 days and read at boot only: restart the VM after a rotation (an upload with the old
token fails with 401).

The mTLS upload replaces the token: the guest dials 192.168.1.251:8445 with the client certificate of `fileserver-client-certificate.yaml` (ClusterIssuer
`fileserver-client`, one DNS name, a disk copied by the cloud-init bootcmd and mounted into the runner container by the drop-in as `FILESERVER_CLIENT_CERT`
and `FILESERVER_CLIENT_KEY`; `FILESERVER_MTLS_URL` is the address). The server certificate comes from the internal CA that the guest already trusts. The disk is fixed at
the start of the VM, so a renewed certificate needs a restart (alert `ISORunnerVMFileserverCertificateStale`).

## Logs

There is no exec into the guest, so the runner units and `github-runner-image-load.service` log to the serial console as well as the journal
(drop-ins from `boot.sh`): `kubectl -n arc-runners-system logs -l kubevirt.io/vm=bootc-iso-runner-vm -c guest-console-log`.

## Egress

The name allowlist of `networkpolicy.yaml`, enforced by the host's Cilium: the upstream rules of the ARC runner pods, whose jobs move here, plus zot
and `gha-cache` (LoadBalancer addresses that Cilium translates to the pods, hence `toEndpoints`), DNS from the LAN router and NTP to Cloudflare by CIDR.
The VM leaves the cluster through the egress gateway (`ciliumegressgatewaypolicy.yaml`).

## Not verified

The egress policy of `networkpolicy.yaml` is the upstream list of the former ARC iso pod and has not been run against a full ISO build and upload.
