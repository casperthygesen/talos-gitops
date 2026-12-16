# Flux webhook (reconcile on push)

The Receiver, its controller and the token copy are in `k8s/infra/flux-hook-system/` (zone `edge`); this directory keeps the Secret `flux-webhook-token`, which External Secrets copies there.
The controller is a second notification-controller started by hand (`deployment.yaml`): the one the flux-operator installs in `flux-system` is scaled to zero (patch in `flux-instance.yaml`; the component stays for the Receiver CRDs, which the operator would delete with it), so no controller with the API access of all Flux controllers is reachable from the webhook. Its image tag and digest follow `distribution.version` of the FluxInstance. The source, kustomize and helm controllers post their events to it on port 9090 (`notification-controller-events`; `--events-addr` in `flux-instance.yaml`, egress and ingress policies in both namespaces). The Receiver path contains a hash of the Receiver's name and namespace, so it changed with the move.

```
GitHub package webhook -> Cloudflare -> tunnel -> cloudflared + Traefik -> notification-controller in flux-hook-system (webhook-receiver) -> OCIRepository flux-system
```

Flux reads the artifact from zot (`docs/registry-mirrors.md`), which `publish-manifests.yaml` fills after ghcr.io. The webhook fires when ghcr.io has the package, so it usually
arrives before the copy in zot is done and finds nothing new; the poll of the FluxInstance (`sync.interval`, 1m) brings the revision in.

## Setup

1. Create the secret `flux-webhook-token` in `flux-system` as a SOPS-encrypted file (command: "Secrets (SOPS)" in the root `readme.md`). It is both the HMAC secret GitHub signs with and the input of the webhook path;
   the command prints the token, which the GitHub webhook below needs.

2. In Cloudflare Zero Trust, on the Traefik tunnel (the one in `ingress-tunnel-system`), add the public hostname
   `flux-hook.portableinfo.cloud` with service `HTTP` `traefik.ingress-system.svc:80`. Do not put Cloudflare Access in front of it:
   GitHub cannot log in.

3. After Flux has applied the Receiver, read its path:

   ```sh
   kubectl -n flux-hook-system get receiver github-receiver -o jsonpath='{.status.webhookPath}'
   ```

4. In GitHub: repository Settings > Webhooks > Add webhook.
   - Payload URL: `https://flux-hook.portableinfo.cloud` + the path from step 3
   - Content type: `application/json`
   - Secret: the token from step 1
   - Events: just the `Package` event (under "Let me select individual events"), sent when the publish-manifests workflow pushes the artifact

   GitHub sends a `ping` on creation. A green tick under Recent Deliveries means it works.

If the token changes, or the Receiver moves, the path changes: read it again and update both the secret and the webhook.
If the webhook stops working, look at `kubectl -n flux-hook-system logs deploy/notification-controller` for `forbidden`: the RBAC (`rbac.yaml`) is the least the controller needs.

## Check

```sh
kubectl -n flux-hook-system get receiver github-receiver   # READY True
kubectl -n flux-system get ocirepository flux-system  # the revision follows a published artifact at once
```
