# Flux webhook (reconcile on push)

```
GitHub package webhook -> Cloudflare -> tunnel -> cloudflared + Traefik -> notification-controller (webhook-receiver) -> OCIRepository flux-system
```

Flux reads the artifact from zot (`docs/registry-mirrors.md`), which `publish-manifests.yaml` fills after ghcr.io. The webhook fires when ghcr.io has the package, so it usually
arrives before the copy in zot is done and finds nothing new; the poll of the FluxInstance (`sync.interval`, 1m) brings the revision in.

## Setup

1. Create the secret `flux-webhook-token` as a SOPS-encrypted file (command: "Secrets (SOPS)" in the root `readme.md`). It is both the HMAC secret GitHub signs with and the input of the webhook path;
   the command prints the token, which the GitHub webhook below needs.

2. In Cloudflare Zero Trust, on the Traefik tunnel (the one in `ingress-tunnel-system`), add the public hostname
   `flux-hook.portableinfo.cloud` with service `HTTP` `traefik.ingress-system.svc:80`. Do not put Cloudflare Access in front of it:
   GitHub cannot log in.

3. After Flux has applied the Receiver, read its path:

   ```sh
   kubectl -n flux-system get receiver github-receiver -o jsonpath='{.status.webhookPath}'
   ```

4. In GitHub: repository Settings > Webhooks > Add webhook.
   - Payload URL: `https://flux-hook.portableinfo.cloud` + the path from step 3
   - Content type: `application/json`
   - Secret: the token from step 1
   - Events: just the `Package` event (under "Let me select individual events"), sent when the publish-manifests workflow pushes the artifact

   GitHub sends a `ping` on creation. A green tick under Recent Deliveries means it works.

If the token changes, the path changes: read it again and update both the secret and the webhook.

## Check

```sh
kubectl -n flux-system get receiver github-receiver   # READY True
kubectl -n flux-system get ocirepository flux-system  # the revision follows a published artifact at once
```
