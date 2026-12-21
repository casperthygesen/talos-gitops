# fileserver

An admin page and a CI upload API in one static Go binary. Files live in an S3 bucket (the shared
Garage, path-style) accessed with [minio-go](https://github.com/minio/minio-go), the only direct dependency (`go.mod`). State is the key prefix a file is under, so there is no database. The pod (`k8s/apps/fileserver`) runs the `admin` and `upload` modes as two containers. A separate Deployment, `fileserver-sync` in `fileserver-sync-system` (zone egress), copies `public/` to Cloudflare R2 with a read-only key; R2 serves the downloads.

| Mode | Port | Mounts | What it does |
|---|---|---|---|
| `--mode=public` | 8080 | `public/` prefix only | `GET /<name>`, no listing. Not deployed: R2 serves the downloads |
| `--mode=admin` | 8081 | whole bucket | List, upload (private), download, delete, move between public and private, show the upload token. No login of its own: only Omni reaches it; deleting and making public need a passkey |
| `--mode=upload` | 8082 | whole bucket | `PUT /v1/files/<name>` with the bearer token; private only (403 for `visibility=public`). Cluster-internal |

```mermaid
flowchart TB
    NET["Internet<br/>shared-files.portableinfo.cloud"] --> R2["Cloudflare R2"]
    OP["Operator"] --> OMNI["Omni service exposer"]
    RUN["ARC runner (arc-runners-system)<br/>env FILESERVER_TOKEN"]
    ES["External Secrets<br/>new token every 30 days"]
    RL["Reloader"]
    subgraph POD["Pod fileserver (fileserver-system)"]
        ADM["admin :8081<br/>shows the token"]
        UPL["upload :8082<br/>checks the token"]
    end
    S1[("Secret fileserver-system/<br/>fileserver-upload-token")]
    S2[("Secret arc-runners-system/<br/>fileserver-upload-token")]
    SYNC["fileserver-sync (fileserver-sync-system)<br/>reads public/, read-only key"]
    subgraph BKT["Garage bucket"]
        D1["public/"]
        D2["private/"]
    end
    SYNC -->|"rclone sync every minute"| R2
    OMNI -->|":8081"| ADM
    RUN -->|":8082"| UPL
    ES --> S1 & S2
    S1 -.-> ADM & UPL
    S2 -.-> RUN
    RL -.->|"restarts the pod when its Secret changes"| POD
    SYNC --> D1
    ADM --> D1 & D2
    UPL --> D1 & D2
```

## Rules

- **Names** are one plain name: `fs.ValidPath`, at most 255 bytes, no `/` or `\`, no control characters, not starting with `.`.
  The object key is `public/<name>` or `private/<name>`, so a name cannot reach another prefix.
- **Visibility is the key prefix.** A name lives under only one of `public/` and `private/` (409 otherwise). Uploading the same name with
  the same visibility replaces the file. The upload API writes only private; a person makes a file public on the admin page. A visibility change is a server-side copy, then a delete (a multipart copy above 5 GiB).
- **Writes are atomic**: the body is streamed to S3 as a multipart upload (16 MiB parts, one buffered in memory at a time, so about
  16 MiB per upload). Only `CompleteMultipartUpload` makes the object visible; any error, too large a body or a
  checksum mismatch aborts the upload. An optional `X-Content-SHA256` header is checked before completing (422 on a mismatch).
- **Limits**: `MAX_FILE_BYTES` per file (413). There is no free-space check: the bucket quota is the limit, and a full bucket is a 500.
- **Downloads** are proxied from S3 with `Range` and `If-*` support (200, 206, 304, 416).
- **Downloads are never pages**: `application/octet-stream`, `attachment`, `nosniff`, `CSP: sandbox`.

## Passkey

Deleting a file and making it public are signed on the admin page with a WebAuthn passkey (ES256, user presence and verification). The server checks the signature itself
(`passkey.go`, the check of `images/elevate-granter`) against the keys in `KEYS_FILE`, so whatever sits in front of it cannot do either. The key signs a hash of the operation, the
name, the target visibility, a nonce and the time (`fileserver/v1|op|len:name|to|nonce|issued`). A request is valid for 120 s (30 s of clock skew) and a nonce works once.
The headers are `X-Passkey-Nonce`, `X-Passkey-Issued`, `X-Passkey-Authenticator-Data`, `X-Passkey-Client-Data` and `X-Passkey-Signature` (base64url).

- An upload through the admin page is always private; a public one is published afterwards with the passkey.
- Making a file private, listing and downloading need none.
- Without `ORIGIN` or without a key, deleting and making public answer 403. `/enroll` on the page creates a passkey and shows its public key for `KEYS_FILE`; a passkey belongs to
  the hostname of the page.

## Upload token

External Secrets writes a new token into the Secret every 30 days (`current` and `rotated-at`); Reloader restarts the pod. The app only
reads the mounted files. Only the upload API accepts the token; the admin page does not show it.

## Metrics

`/metrics` and `/healthz` are on `HEALTH_ADDR`, which Omni does not route to: requests, uploads by result, files and bytes per visibility
(a bucket listing per scrape) and the last token rotation.

## Configuration

| Variable | Default | Modes |
|---|---|---|
| `S3_ENDPOINT` | required, e.g. `http://garage.garage-system.svc.cluster.local:3900` | all |
| `S3_REGION` | `garage` | all |
| `S3_BUCKET` | required | all |
| `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | required | all |
| `QUOTA_BYTES` | 0: unknown, the admin page shows only the used bytes | admin |
| `LISTEN_ADDR` | `:8080`, `:8081`, `:8082` | all |
| `TRUSTED_LISTEN_ADDR` | unset | upload: a second listener on `127.0.0.1:<port>` without the token check, for the mTLS sidecar that authenticates the caller; every container of the pod can reach it, and a non-loopback address stops the pod |
| `HEALTH_ADDR` | `:9102` | all |
| `MAX_FILE_BYTES` | 8 GiB | admin, upload |
| `TOKEN_DIR` | `/var/run/fileserver-token` | admin, upload |
| `PUBLIC_URL` | none: "Copy link" for public files | admin |
| `UPLOAD_URL` | none: "Copy curl" for the token | admin |
| `ORIGIN` | none: deleting and making public are refused. The https origin of the admin page | admin |
| `KEYS_FILE` | `/etc/fileserver/keys.pem`: PEM public keys (SPKI, P-256) of the trusted passkeys; missing or empty: refused | admin |

Run the tests with `go test -race ./...`.
