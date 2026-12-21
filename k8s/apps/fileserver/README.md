# fileserver

An admin API and a CI upload API in one pod (`fileserver-system`, zone core), the admin page as an edge proxy (`fileserver-admin-ui-system`), and the R2 sync in its own namespace (`fileserver-sync-system`, zone egress). Public downloads are served by Cloudflare R2. The app: `images/fileserver/README.md`.

| Port | Service | Reached by |
|---|---|---|
| 8443 admin API (mTLS) | `fileserver-admin-api` | the admin page pod, with its SPIRE identity |
| 8080 admin page | `fileserver-admin` in `fileserver-admin-ui-system` | the Omni exposer, prefix `files` |
| 8444 upload (mTLS) | `fileserver-upload-mtls` | the upload runner pod (`arc-runners-bootc-files`), with its SPIRE identity; `PUT /v1/files/*` only |
| 8082 upload | `fileserver-upload` | the ARC runners, with the token |
| 8082 upload | `fileserver-upload-lb` (192.168.1.251) | the runner VM `bootc-iso-runner-vm`, which cannot resolve cluster names, with the token |
| 8445 upload (mTLS) | `fileserver-upload-lb` (192.168.1.251) | the runner VM `bootc-iso-runner-vm`, with a client certificate of the ClusterIssuer `fileserver-client`; `PUT /v1/files/*` only |

Downloads: `https://shared-files.portableinfo.cloud/<name>`, the R2 bucket `homeserver-files`, a Cloudflare custom domain.

## Admin page

The page is an Envoy proxy in `fileserver-admin-ui-system` (zone edge) that holds no Secret and no token. Its call to the admin API is mTLS with a SPIRE
certificate (`spiffe://spire.portableinfo.cloud/ns/fileserver-admin-ui-system/sa/fileserver-admin-ui`). The `mtls` sidecar of the fileserver pod accepts only that
identity and routes only the calls the page makes (list, upload, download, delete, move, info); `/api/token` is not routed, so the page does not show the upload token.
The admin container listens on the loopback of the pod.

Deleting a file and making it public need a passkey signature: the admin container checks it against the public keys in `keys.pem` (ConfigMap
`fileserver-passkeys`, mounted at `/etc/fileserver`) for the page origin in `ORIGIN`. With no key in the file both answer 403. To add a key, open
`/enroll` on the page, create the passkey, and put the PEM it shows into `keys.pem` in a pull request.

## Downloads from R2

The `fileserver-sync` Deployment (`sync/`) copies `public/` of the Garage bucket `fileserver` to a Cloudflare R2 bucket every minute (`rclone sync`, so a file deleted or moved to
private here is removed from the bucket too). Cloudflare serves the bucket on `shared-files.portableinfo.cloud`, so downloads never reach
the pod or Garage. It stays idle until the Secret `fileserver-r2` exists. It reads Garage with the read-only key `fileserver-sync-s3-key`.

1. Cloudflare > R2: create a bucket, an API token with Object Read & Write on that bucket only, and note the account's S3 endpoint.
2. Put `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_ENDPOINT` (`https://<account-id>.r2.cloudflarestorage.com`) and
   `R2_BUCKET` in `fileserver-r2.enc.yaml` (SOPS, namespace `fileserver-system`). An ExternalSecret copies it into `fileserver-sync-system`, and Reloader restarts the pod. The Garage bucket is the source of truth, one way: a file deleted or made private here disappears from R2
   within a minute or two. A sync that would delete more than 50 files fails (`--max-delete 50`) and is retried; raise it for a bulk clean-up.
3. Check `kubectl -n fileserver-sync-system logs deploy/fileserver-sync` until the first sync has finished.
4. Cloudflare: bucket > Settings > Custom domains > `shared-files.portableinfo.cloud`, a WAF rate-limiting rule and a Transform Rule for
   HSTS and `nosniff`.

## Upload token

External Secrets generates the token (`k8s/infra/secret-store/password.yaml` and `pushsecret.yaml`, a Password generator and a PushSecret
that replaces it every 30 days) in the namespace `secret-store-system`. An ExternalSecret in `fileserver-system` and one in
`arc-runners-system` (`external-secrets.yaml`) copy it into the Secret `fileserver-upload-token` within 15 minutes, and Reloader
restarts the fileserver. The runners read `FILESERVER_TOKEN` when they start; an upload that is running during
a rotation fails and is retried. The admin page does not show it.

To rotate the token now, delete the key `current` in the Secret `secret-store-system/fileserver-upload-token`, or wait for the next 30 days.

## Upload from a workflow

```yaml
- run: |
    echo "::add-mask::$FILESERVER_TOKEN"
    curl --fail --retry 3 --max-time 3600 -T "$FILE" -H "Authorization: Bearer $FILESERVER_TOKEN" \
      -H "X-Content-SHA256: $(sha256sum "$FILE" | cut -d' ' -f1)" "$FILESERVER_URL/v1/files/$(basename "$FILE")"
```

Every job on those runners can read the token, so keep the runners private. Alerts are in `prometheusrule.yaml`.
