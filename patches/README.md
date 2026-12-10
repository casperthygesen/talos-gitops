# Talos patches

Machine config patches, applied by hand in Omni (nothing here is applied by Flux). One directory per Omni cluster:

| Path | Apply as |
|---|---|
| `homelab/cluster/` | cluster patches of `homelab` (all nodes) |
| `homelab/control-plane/` | patches of the `homelab` control-plane machine set |
| `homelab/nodes/<node>/` | machine patches of that node only (`lvm.yaml`: its LVM volumes, `rack.yaml`: its rack label); `<node>` is the machine suffix (`talos-<node>-…`) |
| `homelab-runners/cluster/` | cluster patches of the single-node cluster in `k8s/virtualmachines/talos-runner-vm` |
| `shared/` | cluster patches used by more than one cluster (`zot-mirrors.yaml`, `image-verification.yaml`) |

File names say what the patch does; there is no order between files. Say in the first comment of a patch which scope it is for when the directory is not enough.
