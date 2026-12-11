---
name: zot-mirror-check
description: Check that a Talos cluster pulls its images through zot and not from upstream, for the homelab nodes and the homelab-runners guest cluster (read-only). Use when asked whether a node relies on zot, after a registry or image verification patch, before an image or Kubernetes upgrade, or when a pull fails with ErrImagePull or "no valid signature".
---

# Is this cluster pulling through zot?

`docs/registry-mirrors.md` explains the path (containerd, Spegel, zot, `skipFallback`). This is how to prove it from the pod, read-only. The Omni patches are applied by hand, so Git says what should be there and the node says what is.

The Reader role cannot read `hosts.toml` or the `RegistryConfigs` resource (sensitive): prove the path from the evidence below, never from those files. The pod cannot reach zot at `192.168.1.240:5000` (`crane` times out): read zot through VictoriaMetrics and its log.

```sh
T="talosctl -n 192.168.1.184,192.168.1.173,192.168.1.146,192.168.1.112"          # homelab nodes (kubectl get nodes -o wide)
G="talosctl --cluster homelab-runners -n talos-runner-vm"                         # the guest in talos-runner-vm, through Omni
$T ls /etc/cri/conf.d/hosts          # one directory per mirrored registry (7) and _backup (Spegel); only "." means no mirror patch
$T get imageverificationrules        # one rule per mirrored registry; empty means unsigned images are accepted
$G ls /etc/cri/conf.d/hosts; $G get imageverificationrules                        # the guest needs both patches (patches/shared/)
$G image list --namespace cri        # what the guest runs; the images to look for in zot
```

- **Who pulls from zot:** `kubectl logs -n registry-system zot-0 -c zot --since=6h` (and `zot-1`). `HTTP API` lines carry `clientIP`, `path` and the containerd `User-Agent`. A node address with 200 on `/v2/<registry>/...` is a pull through zot; 404 on a `sha256-<digest>.sig` tag is the signature lookup, normal. The guest is the VM pod IP (`kubectl get vmi -n arc-runners-system talos-runner-vm -o wide`); no containerd lines from it means it does not use zot.
- **Spegel misses:** `talosctl -n <ip> logs cri | grep 'trying next host'` shows Spegel answering 404 and containerd going on to zot, which is the intended order.
- **Is an image in zot and signed:** `curl -s -G http://vmsingle-vm.victoria-metrics-system.svc:8428/api/v1/query --data-urlencode 'query=zot_image_untrusted{image="<registry>/<repo>:<tag>"}'`: 0 trusted, 1 held but unsigned or untrusted, no series not held. A new tag is 1 until the `mirror-signer` job has run (minutes), and a node with verification refuses it until then.
- **Failure reading:** `ErrImagePull` with a 404 in zot's log means the copy is missing (run `mirror-images.yaml`); `no valid signature found` in `talosctl logs cri` means it is there but not signed yet.
- **Before an upgrade:** every image of the new Kubernetes or Talos version must be signed in zot first (`.github/mirror/mirrored-images-talos.yaml` for the nodes' Kubernetes images; the guest's Flux follows `distribution.version`, `scripts/ci/update-guest-flux.sh`). The guest's Kubernetes version is not tied to `talos.env`.
- **Not covered by the mirror:** the Talos installer image (`factory.talos.dev`) comes from upstream on every cluster, and registries outside the seven (see `patches/shared/zot-mirrors.yaml`) are pulled unverified from upstream.
- **State what you did not prove:** an image already in a node's store is not pulled or verified again, so a good `ls` does not show past pulls. A pull test proves only the node that pulled.
