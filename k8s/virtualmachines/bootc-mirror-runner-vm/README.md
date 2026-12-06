# bootc-mirror-runner-vm on KubeVirt

The second mirror runner (issue #1868): a [github-runner-bootc](https://github.com/casperthygesen/github-runner-bootc) host with 1 ephemeral runner
instance that carries the label `arc-mirror`, like the Talos VM runner (`talos-runner-vm/`). Either one takes a mirror job; one VM down leaves one runner.
1 vCPU, 2 GiB, an 80Gi `lvm-fast` filesystem volume (the CDI importer cannot open a raw block volume here), UEFI, pod network with no ingress, on a
different node than `talos-runner-vm` (pod anti-affinity across the namespaces).

## Bring-up

1. The Secret `bootc-mirror-runner-vm-app` in `secret-store` (`k8s/infra/secret-store/bootc-mirror-runner-vm-app.enc.yaml`, SOPS) holds the GitHub App of the
   runner: `app-id`, `installation-id` and `private-key.pem`. It is a copy of `k8s/apps/arc-runner/bootc-files-auth.enc.yaml` (the App of `arc-files-bootc`;
   the other scale sets authenticate with a token, which the host cannot use) with the keys renamed. The App has to be installed on
   `casperthygesen/talos-gitops` with repository administration (runners of a repository scope), and `installation-id` has to be the one of that installation:
   it can differ from the one for `github-runner-bootc` (Settings, Applications, the App, Configure).
2. Flux creates the VM. CDI imports the containerDisk `ghcr.io/casperthygesen/github-runner-bootc/containerdisk:latest` (built by `publish-containerdisk.yaml`
   there; it has to exist first) into the volume.
3. At the first boot cloud-init (`externalsecret.yaml` renders the user data) stores the App with `github-runner-seed-app`, writes the CA of zot's
   certificate and starts the instances. The runners appear in GitHub under the label `arc-mirror`.

## What the guest needs

- **zot** at `192.168.1.240:5000`, by address, with the CA of its certificate: the user data writes it to `/etc/github-runner/zot-ca.crt` and a
  drop-in mounts it into the runner container, where `RUNNER_UPDATE_CA_CERTS=1` adds it to the trust store for skopeo and the Go tools. zot has no authentication.
- **Tools.** The host runs GitHub's stock runner image, which has no skopeo, jq or PyYAML. The mirror jobs install what is missing
  (`.github/actions/mirror-tools`, and a step in the two jobs that only copy); on the Talos VM runner the image has them and the step does nothing.
- **Egress** is the name allowlist of `networkpolicy.yaml`, enforced by the host's Cilium (DNS from the LAN router through Cilium's DNS proxy, as in
  `talos-runner-vm/`). It lists the registries, GitHub, the tool hosts of the mirror workflows, the Ubuntu package hosts and NTP.

## Recreate

Delete the DataVolume and PVC: KubeVirt creates them again and CDI imports a fresh disk, which seeds again at its first boot. Remove the old runners
in GitHub if they are still listed.

## Not verified

None of this has run: the VM, the import of the containerDisk, the user data, the CA mount, a mirror job on the host (and the packages it installs),
and the label sharing with the Talos VM runner. The first boot's serial log is `kubectl -n bootc-mirror-runner-vm logs -l kubevirt.io/vm=bootc-mirror-runner-vm -c guest-console-log`.
