# Get into a VM that has no SSH seeded

Applies to the VMs that nobody can log into by default:

| VM | Namespace | OS | Account in the image | Guide |
|---|---|---|---|---|
| `bootc-pool-runner-vm` | `arc-runners-system` | [github-runner-bootc](https://github.com/casperthygesen/github-runner-bootc) (Fedora bootc) | none | [bootc VMs](#bootc-vms-mirror-and-pool) |
| `bootc-mirror-runner-vm` | `arc-runners-system` | github-runner-bootc | none | [bootc VMs](#bootc-vms-mirror-and-pool) |
| `talos-runner-vm` | `arc-runners-system` | Talos Linux | none, and no shell or SSH at all | [Talos VM](#talos-runner-vm) |

`claude-vm` and `homeserver-vm` have SSH seeded (`k8s/virtualmachines/claude-vm/README.md`); they are not covered here.

## Before you start

- Use the owner's kubeconfig (`config/kubeconfig.yaml`, loaded by `.envrc`). The Elevate tiers (`k8s/apps/cockpit-system/clusterrole-elevated.yaml`) do not
  grant the KubeVirt subresources `console`, `portforward` and `vnc`, so a token from the Elevate page is not enough.
- `virtctl` is not in `mise.toml`. Download the release that matches the cluster's KubeVirt from
  <https://github.com/kubevirt/kubevirt/releases> (`kubectl -n kubevirt get kubevirt -o jsonpath='{.items[0].status.observedKubeVirtVersion}'`).
  The Claude VM cannot reach the cluster, so run these steps on your own machine.
- The VMs run on the `homelab` cluster. `talos-runner-vm` is also the single node of the Omni cluster `homelab-runners`, which has its own kubeconfig
  (`config/homelab-runners-kubeconfig.yaml`).
- `virtctl console`, `port-forward` and `ssh` go through the Kubernetes API and `virt-handler`, not through the VM pod's network policy, which admits no ingress.
  (Not verified on this cluster: if a step is refused, check the API server's audit log before changing a network policy.)

## bootc VMs (mirror and pool)

The image carries no user, password or SSH key (`docs/install.md` of github-runner-bootc: "If you lose access, reinstall"). `sshd` runs, but the
disk authorizes only a throwaway key, so nobody can log in. A login prompt on the console is of no use: there is no account to type.

### 1. Look without logging in

Nothing here changes the guest, and none of it needs an account.

```sh
export NS=arc-runners-system VM=bootc-pool-runner-vm   # or bootc-mirror-runner-vm

# boot, cloud-init and the runner units (the pool VM also logs github-runner@ and the image load there)
kubectl -n $NS logs -l kubevirt.io/vm=$VM -c guest-console-log --tail=200

# what the guest agent reports: OS, hostname, addresses, file systems, logged-in users (qemu-guest-agent is enabled in the image)
virtctl -n $NS guestosinfo $VM
virtctl -n $NS fslist $VM
virtctl -n $NS userlist $VM

# KubeVirt's view: phase, node, conditions, guest agent connected
kubectl -n $NS get vmi $VM -o yaml
kubectl -n $NS get vm $VM
```

- The serial console shows the kernel (`console=ttyS0,115200n8`), cloud-init and the units that log to the console. `virtctl -n $NS console $VM` attaches to it
  live (leave with `Ctrl+]`), but it ends at a `login:` prompt.
- The Update VMs page (`vm-upgrade`) shows whether the guest still reports its booted and staged deployment. A VM whose last poll is old is not running
  the poller or has no network.
- GitHub shows whether the runners registered: Settings, Actions, Runners of the repository (`bootc-pool` or `arc-mirror`).

### 2. Get a shell: seed a key through cloud-init

`cloud-init` runs `users` and `ssh_authorized_keys` once per instance, and KubeVirt keeps the instance id of a VM, so adding them to the user data of an existing
VM does nothing. A `bootcmd` runs on every boot, so use that.

1. Check the runners are idle (GitHub, Settings, Actions, Runners): the restart in step 4 kills a running job.
2. Make a key for this: `ssh-keygen -t ed25519 -f ~/.ssh/vm-break-glass -C "break-glass $(date +%F)"`.
3. Add the public key to the user data. It is in Git, so this is a pull request, and Flux and External Secrets would overwrite a hand edit within the refresh interval (1 h).
   - `bootc-mirror-runner-vm` and `bootc-pool-runner-vm`: `externalsecret.yaml` of the VM, a new first item under `bootcmd:`:

     ```yaml
     - |
       install -d -m 0700 /root/.ssh
       echo 'ssh-ed25519 AAAA... break-glass' >> /root/.ssh/authorized_keys
       chmod 0600 /root/.ssh/authorized_keys
       restorecon -R /root/.ssh || true
     ```

     The pool VM's user data is a Secret only from the pull request that adds it to the Update VMs page; before that it is inline in `virtualmachine.yaml`
     (`spec.template.spec.volumes[cloudinitdisk].cloudInitNoCloud.userData`), where it counts against KubeVirt's 2048 byte limit.
   - A public key is not a secret, so it is safe in Git. Never put a password or private key there.
4. After Flux has applied it (the Secret changes within the refresh interval; `kubectl -n $NS get externalsecret`), restart the VM, because KubeVirt reads the user data
   at start: `virtctl -n $NS restart $VM`. The guest keeps its disk; the runners come back by themselves.
5. Log in as `root` (Fedora's sshd allows root with a key and not with a password, which is what `--root-ssh-authorized-keys` of github-runner-bootc relies on):

   ```sh
   virtctl -n $NS ssh -i ~/.ssh/vm-break-glass root@vmi/$VM
   # or, through a port-forward, for scp and other tools
   virtctl -n $NS port-forward vmi/$VM 2222:22 &
   ssh -i ~/.ssh/vm-break-glass -p 2222 root@127.0.0.1
   ```

6. Useful on the host (github-runner-bootc):

   ```sh
   systemctl status 'github-runner@*' github-runner-image-load github-runner-update chronyd vm-upgrade-poll.timer
   journalctl -u github-runner-image-load -u 'github-runner@1' -b --no-pager | tail -100
   podman ps -a; podman logs github-runner-1      # the runner container (name may differ: podman ps)
   bootc status                                   # booted and staged deployment
   ls /etc/containers/systemd/github-runner@.container.d/ /etc/github-runner/
   cat /var/lib/cloud/instance/user-data.txt      # root only; holds the seeded App key until you delete it
   ```

7. Clean up when you are done, in this order: remove the `bootcmd` item (pull request), then in the guest delete the line from `/root/.ssh/authorized_keys`
   (it stays on the disk otherwise), then restart the VM. Delete the private key.

A job on these hosts is root on the host (privileged profile). A key in `/root/.ssh` is therefore readable by a job: use a key made for this, keep it in
the guest only as long as you need it, and treat any key that stayed in a guest for a running runner as exposed.

### 3. The guest does not boot, or the step above cannot reach it

Recreate the VM: it keeps no state that is not in Git or GitHub. Delete the DataVolume and PVC (`bootc-pool-runner-vm-rootdisk` and the PVC of the same name,
through the Elevate page or the owner's kubeconfig); KubeVirt creates them again, CDI imports a fresh disk and cloud-init seeds the runners at the first boot.
Remove the old runners in GitHub if they are still listed (`k8s/virtualmachines/bootc-mirror-runner-vm/README.md`, "Recreate").

If the disk itself must be read (for example to see why it does not boot), stop the VM, mount the PVC's `disk.img` in a pod and read it offline. This was not tried
here, and the pod needs an image that zot has and a policy exemption for `losetup`, so prefer the recreate:

1. Suspend Flux for the VM first, or it starts the VM again: `flux suspend kustomization <name>` for the one that holds `k8s/virtualmachines`, then `virtctl -n $NS stop $VM`.
2. In a privileged pod with the PVC mounted: `losetup -fP --show /pvc/disk.img`, `lsblk`, mount the xfs root partition read-only.
3. The deployment is under `ostree/deploy/default/deploy/<hash>.0/`; the root user's home is `ostree/deploy/default/var/roothome/` (`/root` is a link to `/var/roothome`). Logs of the
   last boot are in `ostree/deploy/default/var/log/journal/`.
4. Unmount, `losetup -d`, delete the pod, `flux resume`, start the VM.

## talos-runner-vm

Talos has no shell, no SSH and no login. `virtctl console` shows the machine's console (boot, the dashboard) and nothing to type into. The supported ways in:

| What | How |
|---|---|
| Boot log | `kubectl -n arc-runners-system logs -l kubevirt.io/vm=talos-runner-vm -c guest-console-log --tail=200` |
| Machine state, logs and services | Omni (Machines, `talos-runner-vm`: logs, dmesg, services), or `talosctl --cluster homelab-runners -n talos-runner-vm <command>` with `config/talosconfig.yaml` |
| Kubernetes | `kubectl --kubeconfig config/homelab-runners-kubeconfig.yaml ...` (Omni's Kubernetes proxy) |
| Upgrade, reset, reboot | Omni, or `talosctl --cluster homelab-runners -n talos-runner-vm upgrade\|reboot\|reset` |

```sh
export TALOSCONFIG=$PWD/config/talosconfig.yaml
talosctl --cluster homelab-runners -n talos-runner-vm dmesg | tail -50
talosctl --cluster homelab-runners -n talos-runner-vm service                # services and health
talosctl --cluster homelab-runners -n talos-runner-vm logs kubelet
talosctl --cluster homelab-runners -n talos-runner-vm get machinestatus
talosctl --cluster homelab-runners -n talos-runner-vm ls /etc/cri/conf.d/hosts
talosctl --cluster homelab-runners -n talos-runner-vm read /etc/cri/conf.d/hosts/ghcr.io/hosts.toml
talosctl --cluster homelab-runners -n talos-runner-vm containers -k          # Kubernetes containers
talosctl --cluster homelab-runners -n talos-runner-vm pcap --interface eth0 | tcpdump -r - -n   # what the node sends
```

- The guest reaches Omni over SideroLink through the egress allowlist, so Omni and `talosctl` work only while the guest has network. If the machine never
  registers, read the console log first: a missing name in `k8s/virtualmachines/talos-runner-vm/networkpolicy.yaml` is the usual cause (its README, "Things to know").
- Before the machine has joined (maintenance mode), the Talos API answers without credentials on port 50000. Reach it through the API server:
  `virtctl -n arc-runners-system port-forward vmi/talos-runner-vm 50000:50000`, then `talosctl --insecure -n 127.0.0.1 -e 127.0.0.1 version`. Not tried here.
- A machine that does not recover: recreate it (delete the DataVolume and PVC, `k8s/virtualmachines/talos-runner-vm/README.md`, "Things to know"). `firmware.uuid` is
  fixed, so Omni recognises the machine again.

## Not verified

None of this was run from the Claude VM, which has no cluster access. The `virtctl` subresource calls through the network policy, `virtctl ssh` as `root`, root login with a
key on the Fedora sshd of the image, the offline disk walk and the maintenance-mode `talosctl` call are from the KubeVirt, Talos and github-runner-bootc documentation and
the repository, not from a run. The `kubectl logs ... guest-console-log` and `talosctl ... ls` commands are the ones the existing READMEs use.
