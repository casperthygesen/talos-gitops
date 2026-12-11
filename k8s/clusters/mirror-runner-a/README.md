# mirror-runner-a

Workloads of the single-node Talos cluster `homelab-runners` in Omni (VM `talos-runner-vm`, `k8s/virtualmachines/talos-runner-vm/`): the ARC controller and one
scale set, `arc-mirror-a`, with the labels `arc-mirror-a` and `arc-mirror`. A second Flux in that cluster applies `k8s/clusters/mirror-runner-a/` from this
repository (public `GitRepository`, no credentials). The host's Flux never reads these paths.

| Path | What |
|---|---|
| `gitrepository.yaml`, `gitops-bootstrap.yaml` | the guest's `GitRepository` and the `Kustomization` that applies this directory (the Flux objects), so a change here needs no manual apply after the first one |
| `arc-controller.yaml`, `arc-runners.yaml` | the `Kustomization`s of the two directories below |
| `arc-controller/` | `gha-runner-scale-set-controller` |
| `arc-runners/` | the scale set (copy of the light set of `k8s/apps/arc-runner/`: no Docker, no privileges, runner image with skopeo); `work` and `tmp` are `emptyDir` |

## Secrets

The cluster has its own age key, not the host's. Files under `k8s/clusters/mirror-runner-a/` are encrypted to its public key only (`.sops.yaml`). The private key is the Secret
`sops-age` in the guest's `flux-system`, and a backup of it, encrypted to the **host's** key, is `k8s/apps/arc-runner/mirror-runner-a-sops-age.enc.yaml`
(not in a kustomization, so the host cluster never creates it).

## Bring-up

Run the commands from the repository root with `.envrc` loaded.

1. Install Flux (the CLI installs only its own version):
   `flux install --components=source-controller,kustomize-controller,helm-controller --kubeconfig config/homelab-runners-kubeconfig.yaml`.
2. The age key, from its backup:
   `sops -d --extract '["data"]["age.agekey"]' k8s/apps/arc-runner/mirror-runner-a-sops-age.enc.yaml | base64 -d | kubectl --kubeconfig config/homelab-runners-kubeconfig.yaml -n flux-system create secret generic sops-age --from-file=age.agekey=/dev/stdin`.
3. `kubectl --kubeconfig config/homelab-runners-kubeconfig.yaml apply -k k8s/clusters/mirror-runner-a` (once: `gitops-bootstrap` then applies this directory from Git).
4. GitHub credential of the scale set: Secret `github-app-auth` (keys `github_app_id`, `github_app_installation_id`, `github_app_private_key`; the GitHub App the homelab scale sets use, namespace `arc-runners-system`) in
   `arc-runners/github-app-auth.enc.yaml`, encrypted to this cluster's key, and listed in `arc-runners/kustomization.yaml`.

## Things to know

- **Memory and disk:** the VM has 4 vCPU, 10 GiB and a 50 GiB disk. Talos, Kubernetes, Flux and ARC take about 2.5 GiB, so a runner is limited to 1 GiB, `maxRunners` is 6 and `minRunners` is 2 (two warm runners). The `emptyDir` volumes of six runners (4 GiB `work`, 1 GiB `tmp`) take at most 30 GiB of the disk.
- **Egress:** all pod egress goes through the VM's name allowlist (`k8s/virtualmachines/talos-runner-vm/networkpolicy.yaml`); a missing name shows as a drop in Hubble.
- **Charts:** source-controller pulls them from zot (`192.168.1.240:5000`), with no fallback to `ghcr.io`: `arc-controller.yaml` and `arc-runners.yaml` set `ZOT_MIRROR_GHCR`, and the OCIRepositories trust zot's CA
  through the Secret `zot-source-ca`. While zot does not hold the charts (an empty zot), set `ZOT_MIRROR_GHCR` to `ghcr.io` in the `postBuild` of both: without a `postBuild` Flux leaves the `${...}` in the url unsubstituted.

## zot client certificate

The runners write to zot as the identity `mirror` with a client certificate. cert-manager issues it on the host (`k8s/infra/post/registry-system/zot-client-mirror-runner-a-certificate.yaml`,
three years, renewed after two); this cluster has no cert-manager, so the Secret is exported once into `arc-runners/zot-client.enc.yaml`. Without that file the runners start and write anonymously.
Run it after the Certificate exists on the host (the Secret appears once Flux has applied it), from the repository root with `.envrc` loaded and the host's kubeconfig; a failed step leaves no file behind:

```sh
(
  set -eo pipefail
  out=k8s/clusters/mirror-runner-a/arc-runners
  kubectl -n registry-system get secret zot-client-mirror-runner-a -o json \
    | jq '{apiVersion:"v1",kind:"Secret",metadata:{name:"zot-client",namespace:"arc-runners-system"},type:"Opaque",data:{"tls.crt":.data["tls.crt"],"tls.key":.data["tls.key"]}}' \
    | sops encrypt --filename-override $out/zot-client.enc.yaml --input-type json --output-type yaml /dev/stdin > $out/zot-client.enc.yaml.new
  mv $out/zot-client.enc.yaml.new $out/zot-client.enc.yaml
  yq -i '.resources += ["zot-client.enc.yaml"]' $out/kustomization.yaml
)
```

Commit both files. After cert-manager renews the certificate (two years after it was issued), repeat the first command; the old copy is valid for another year.
