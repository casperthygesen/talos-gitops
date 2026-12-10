# talos-runner-vm on KubeVirt

A single-node Talos cluster managed by Omni (SaaS), intended as the mirror runner that pushes to zot ([issue #1868](https://github.com/casperthygesen/talos-gitops/issues/1868)): 4 vCPU, 10 GiB,
a 50Gi `lvm-fast` disk (a filesystem volume, like claude-vm: the CDI importer cannot open a raw block volume here), UEFI, pod network with no ingress and no Service, in `arc-runners-system` next to the ARC runners (the namespace policies of [`k8s/apps/arc-runner/`](../../../k8s/apps/arc-runner/) skip the VM pods and their CDI importers, which have their own allowlists).

## Bring-up

1. The disk is the Image Factory `nocloud` image of a schematic with the `siderolabs/qemu-guest-agent` extension ([`virtualmachine.yaml`](virtualmachine.yaml)). A new schematic: `POST https://factory.talos.dev/schematics` with the schematic YAML returns its ID. Keep the Talos version in step with the one Omni installs for the cluster.
2. Create the Secret `talos-runner-vm-join-config` in the `secret-store-system` namespace (see "Join token" below). It holds the join token, so it never goes into Git.
3. Flux creates the VM. CDI imports the disk, the guest reads the join config from cloud-init and the machine registers in Omni.

## Join token

The guest joins Omni with a Machine Join Config, passed as cloud-init user data from Secret `talos-runner-vm-join-config` (an [ExternalSecret](externalsecret.yaml) copies it from
`secret-store-system`). It is read on the first boot of a fresh disk only: a machine that already registered in Omni does not need it again, but a recreated disk does.

Create or replace it:

1. In Omni, **Machine Management, Join Tokens**: create a token for this VM (and revoke the old one if it was exposed).
2. On the **Home** page, click **Download Machine Join Config**. It saves `~/Downloads/machine-config.yaml` (a `SideroLinkConfig` with the account's `siderolink` host and the token).
   **Enable the gRPC tunnel:** append `&grpc_tunnel=true` to the end of the `apiUrl:` line (what `omnictl jointoken machine-config --use-grpc-tunnel` generates).
   The network policy allows only the SideroLink hostname on TCP 443, and without the tunnel the guest needs UDP to WireGuard peer addresses that the policy does not allow.
3. Load it, then delete the local file:

   ```sh
   kubectl -n secret-store-system create secret generic talos-runner-vm-join-config --from-file=machine-config.yaml=$HOME/Downloads/machine-config.yaml \
     --dry-run=client -o yaml | kubectl apply -f -
   rm ~/Downloads/machine-config.yaml
   ```

4. Make External Secrets copy it now (otherwise within the hour):
   `kubectl -n arc-runners-system annotate externalsecret talos-runner-vm-join-config force-sync=$(date +%s) --overwrite`
5. The new token only takes effect on a fresh boot of the VM with a new disk: delete the DataVolume and PVC (see "Recreate"), and remove the old machine in Omni if it is still listed.

Cluster recreated from the Omni cluster template: the machine stays in Omni, so only the cluster is recreated there and no new token is needed.

## The Omni cluster

In Omni, create a cluster with the machine as its only control plane node (no workers), Talos `1.14.6`, and these cluster patches: [`patches/shared/zot-mirrors.yaml`](../../../patches/shared/zot-mirrors.yaml)
(registry mirrors and the CA for zot, as on the homelab nodes), [`patches/shared/image-verification.yaml`](../../../patches/shared/image-verification.yaml)
(only signed copies are used) and [`patches/homelab-runners/cluster/single-node.yaml`](../../../patches/homelab-runners/cluster/single-node.yaml) (own pod and service ranges). Omni schedules workloads on the control plane of a cluster without workers by itself.

## Workloads in the cluster

The cluster runs the ARC controller and the scale set `arc-mirror-a` (everything in [`k8s/clusters/mirror-runner-a/`](../../../k8s/clusters/mirror-runner-a/), details in
[`k8s/clusters/mirror-runner-a/README.md`](../../../k8s/clusters/mirror-runner-a/README.md)). A second Flux in the guest applies them from this repository. One-time bring-up, from the repository root with `.envrc` loaded, with the kubeconfig of the Omni cluster `homelab-runners`
([`config/homelab-runners-kubeconfig.yaml`](../../../config/homelab-runners-kubeconfig.yaml)):

1. Install Flux. The CLI installs only its own version (`flux --version`; the host's Flux Operator runs the version of [`k8s/clusters/homelab/flux-instance.yaml`](../../../k8s/clusters/homelab/flux-instance.yaml), which can differ):
   ```sh
   flux install --components=source-controller,kustomize-controller,helm-controller --kubeconfig config/homelab-runners-kubeconfig.yaml
   kubectl --kubeconfig config/homelab-runners-kubeconfig.yaml -n flux-system get pods   # three controllers Running
   ```
2. The age key of the cluster, which decrypts `github-app-auth`. It is in Git, encrypted to the host's key ([`k8s/apps/arc-runner/mirror-runner-a-sops-age.enc.yaml`](../../../k8s/apps/arc-runner/mirror-runner-a-sops-age.enc.yaml); its public key is in [`.sops.yaml`](../../../.sops.yaml)):
   ```sh
   sops -d --extract '["data"]["age.agekey"]' k8s/apps/arc-runner/mirror-runner-a-sops-age.enc.yaml | base64 -d |
     kubectl --kubeconfig config/homelab-runners-kubeconfig.yaml -n flux-system create secret generic sops-age --from-file=age.agekey=/dev/stdin
   ```
3. The Flux objects of the cluster:
   ```sh
   kubectl --kubeconfig config/homelab-runners-kubeconfig.yaml apply -k k8s/clusters/mirror-runner-a   # once: gitops-bootstrap then applies the directory from Git
   ```
4. Check: `kubectl --kubeconfig config/homelab-runners-kubeconfig.yaml get gitrepository,kustomization -n flux-system` and
   `kubectl --kubeconfig config/homelab-runners-kubeconfig.yaml -n arc-runners-system get pods` (the runners) and `kubectl --kubeconfig config/homelab-runners-kubeconfig.yaml -n arc-controller-system get pods` (the controller and the scale set listener); the scale set shows up under Settings,
   Actions, Runners of the repository.

The node pulls images from zot only, never from upstream: an image that zot lacks fails to pull. Before upgrading Kubernetes or Talos in this cluster, check that the images of the new version are in the
[mirror lists](../../../.github/mirror/). The installer image (`factory.talos.dev`) and the charts of the guest's Flux come straight from upstream, through the VM's egress allowlist ([`networkpolicy.yaml`](networkpolicy.yaml)).

## Check the registry patches

```sh
talosctl --cluster homelab-runners -n talos-runner-vm ls /etc/cri/conf.d/hosts        # one directory per mirrored registry
talosctl --cluster homelab-runners -n talos-runner-vm get imageverificationrules     # one rule per mirrored registry
```

## Looking at the guest

Talos has no shell and no SSH. Its boot log is on the serial console: `kubectl -n arc-runners-system logs -l kubevirt.io/vm=talos-runner-vm -c guest-console-log --tail=100`.
After the machine has joined, Omni (Machines, the machine) is the supported way in.

## Things to know

- **Node selection:** pinned to `kubevirt.io/schedulable` nodes. `lvm-fast` ties the disk to the node it was first scheduled on, so the VM cannot migrate.
- **Machine identity:** `firmware.uuid` is fixed so Omni can recognise the machine after the VM is recreated.
- **Egress:** an allowlist by name on the VM pod ([`networkpolicy.yaml`](networkpolicy.yaml)), enforced by the host's Cilium, so the namespace needs no `deny-world-egress` or Polaris exemption.
  The guest asks the LAN router for DNS (`dnsPolicy: None`) and the policy sends that DNS through Cilium's DNS proxy, which is how `toFQDNs` learns addresses; a guest on the kube-dns ClusterIP gets no answers.
  The SideroLink host of the Omni account is the one name allowed for the Omni connection; a name that is missing shows up as a machine that never registers.
- **Recreate:** delete the DataVolume and PVC (Elevate page); the VM recreates the DataVolume from its template and CDI imports the image again. A change to the DataVolume template does not reach an existing DataVolume, so delete it too.
