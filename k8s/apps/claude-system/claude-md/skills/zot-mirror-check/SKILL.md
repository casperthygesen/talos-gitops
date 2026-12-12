---
name: zot-mirror-check
description: Check that a Talos cluster pulls its images through zot and not from upstream, for the homelab nodes and the isolated cluster homelab-runners (read-only). Use when asked whether a node relies on zot, after a registry or image verification patch, before an image or Kubernetes upgrade, or when a pull fails with ErrImagePull or "no valid signature".
---

# Is this cluster pulling through zot?

`docs/registry-mirrors.md` explains the path (containerd, Spegel, zot, `skipFallback`). This is how to prove it from the pod, read-only. The Omni patches are applied by hand, so Git says what should be there and the node says what is.

The Reader role cannot read `hosts.toml` or the `RegistryConfigs` resource (sensitive): prove the path from the evidence below, never from those files. The pod cannot reach zot at `192.168.1.240:5000` (`crane` times out): read zot through VictoriaMetrics and its log.

```sh
T="talosctl -n 192.168.1.184,192.168.1.173,192.168.1.146,192.168.1.112"          # homelab nodes (kubectl get nodes -o wide)
G="talosctl --cluster homelab-runners -n talos-runner-vm"                         # the isolated cluster in talos-runner-vm, through Omni
$T ls /etc/cri/conf.d/hosts          # one directory per mirrored registry (7) and _backup (Spegel); only "." means no mirror patch
$T get imageverificationrules        # one rule per mirrored registry; empty means unsigned images are accepted
$G ls /etc/cri/conf.d/hosts; $G get imageverificationrules                        # the isolated cluster needs both patches (patches/shared/)
$G image list --namespace cri        # what the isolated cluster runs; the images to look for in zot
```

- **Who pulls from zot:** `kubectl logs -n registry-system zot-0 -c zot --since=6h` (and `zot-1`). `HTTP API` lines carry `clientIP`, `path` and the containerd `User-Agent`. A node address with 200 on `/v2/<registry>/...` is a pull through zot; 404 on a `sha256-<digest>.sig` tag is the signature lookup, normal. The isolated cluster's address is its VM pod IP (`kubectl get vmi -n arc-runners-system talos-runner-vm -o wide`). Lines from containerd prove the path; **no lines prove nothing**: a configured node can run for hours from its local store, and Spegel hits never reach zot. Report "inconclusive" unless a pull of an image the node did not have was observed (a pod with a new image or tag).
- **Spegel misses:** `talosctl -n <ip> logs cri | grep 'trying next host'` shows Spegel answering 404 and containerd going on to zot, which is the intended order.
- **Is an image in zot and signed:** `curl -s -G http://vmsingle-vm.victoria-metrics-system.svc:8428/api/v1/query --data-urlencode 'query=zot_image_untrusted{image="<registry>/<repo>:<tag>"}'`: 0 trusted, 1 held but unsigned or untrusted, no series not held. The series is a filtered snapshot of the registry page's poller, so no series and an old value are both unknown: compare `zot_signature_check_timestamp_seconds` with now (the `ZotSignatureCheckStale` alert watches it) before relying on a verdict for an upgrade. A new tag is 1 until the `mirror-signer` job has run (minutes), and a node with verification refuses it until then.
- **Failure reading:** match the failing request first. In zot's log, 404 on `/manifests/<tag or digest>` of the image itself means the copy is missing (run `mirror-images.yaml`); 404 only on `sha256-<digest>.sig` while the image answers 200 is the signature lookup. `no valid signature found` in `talosctl logs cri` means the pull reached zot and verification failed: the signature may be missing (the `mirror-signer` has not run yet) or wrong (key or digest); check `zot_image_untrusted` and the signer's Job log before concluding which.
- **Before an upgrade:** every image of the new Kubernetes or Talos version must be signed in zot first (`.github/mirror/mirrored-images-talos.yaml` for the nodes' Kubernetes images; the isolated cluster's Flux manifests are generated from the same `distribution.version` by `scripts/ci/update-isolated-flux.sh`, so its controller images are the listed ones). The isolated cluster's Kubernetes version is not tied to `talos.env`.
- **Not covered by the mirror:** the Talos installer image (`factory.talos.dev`) comes from upstream on every cluster, and registries outside the seven (see `patches/shared/zot-mirrors.yaml`) are denied by the last rule of `patches/shared/image-verification.yaml`, once that patch is applied. The installer is verified keyless against the Image Factory signer.
- **State what you did not prove:** an image already in a node's store is not pulled or verified again, so a good `ls` does not show past pulls. A pull test proves only the node that pulled.
