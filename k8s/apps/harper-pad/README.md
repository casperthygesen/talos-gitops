# harper-pad

Sync service, admin UI and database for [harper-pad](https://github.com/casperthygesen/harper-pad)
(design: `docs/sync.md` in that repository).

```
phone / desktop -> Cloudflare -> tunnel -> cloudflared (ingress-tunnel-system) -> Traefik (ingress-system) -> harper-pad-sync -> harper-pad-db
operator        -> Cloudflare Access -> tunnel -> cloudflared (sidecar) -> harper-pad-admin (127.0.0.1) -> harper-pad-db
```

| Resource | What |
|---|---|
| `harper-pad-db` | CloudNativePG cluster. Client-certificate auth only (cert-manager issues the certificates), no passwords |
| `harper-pad-sync` | The API in `harper-pad-sync-system` (zone `edge`: it parses requests from the internet). Reached only from Traefik (`ingressroute.yaml` adds headers and a body cap). The database client certificate (`harper_sync`) and the pull secret are copies made by External Secrets |
| `harper-pad-admin` | Admin UI in `harper-pad-admin-system` (zone `edge`: the internet can reach it). No Service; listens on loopback and is reached only by its own `cloudflared` sidecar. The database client certificate (`harper_ui`, no DDL, no notes) and the pull secret are copies made by External Secrets; it waits for the schema (`MIGRATIONS=wait`) |
| `ciliumnetworkpolicy.yaml` | Default deny for the migrate Job, then only what is needed; the database accepts the migrate Job and the two edge apps |

Cloudflare owns DNS and TLS. There is no certificate or LAN address for the API.

## Images

Both Deployments run `ghcr.io/casperthygesen/harper-pad-sync` and `-admin`, and follow the application's contract for ports, probes and
env. The sync probes (`/healthz`, `/readyz`) are served on the metrics port `:9102`, which Traefik does not route, so neither is
public (the kubelet reaches the port directly). The admin has no probes (loopback).

**The two images are versioned together.** The admin applies the schema and a new sync image is not ready until the matching admin has
applied it, so bump both in one pull request.

**Image pull secret.** `github-auth` in `harper-pad-system` is SOPS-encrypted (see "Secrets (SOPS)" in the root `readme.md`); the sync and admin ServiceAccounts use copies External Secrets makes in `harper-pad-sync-system` and `harper-pad-admin-system`.

## Tunnel tokens

Two remotely managed tunnels are needed, so the admin app is never reachable through Traefik.
Create them in Cloudflare Zero Trust (Networks > Tunnels) and copy each tunnel's token.

### 1. Sync tunnel (`ingress-tunnel-system`)

In the tunnel's **Public hostname** tab add `harper-sync.portableinfo.cloud` with service
`HTTP` `traefik.ingress-system.svc:80`. Cloudflare creates the DNS record.

The token Secret and its handling are described in `k8s/infra/ingress-tunnel-system/README.md`.

### 2. Admin tunnel (sidecar in the admin pod, namespace `harper-pad-admin-system`)

Add the admin hostname with service `HTTP` `localhost:9001`, then put a Cloudflare Access
application with your OIDC login in front of that hostname (the app has no login of its own).

The token is the SOPS-encrypted Secret `harper-pad-admin-tunnel` in `harper-pad-system` (`admin-tunnel.enc.yaml`); External Secrets copies it into `harper-pad-admin-system`.

The admin Deployment runs with `replicas: 1` and starts once the copy exists.

### Check

```sh
kubectl -n ingress-tunnel-system logs deploy/cloudflared | grep -i 'registered tunnel connection'
kubectl -n harper-pad-admin-system logs deploy/harper-pad-admin -c cloudflared | grep -i 'registered tunnel connection'
```

## Also in Cloudflare

Turn on **Always Use HTTPS** for the zone.

## Try it

```sh
curl -i https://harper-sync.portableinfo.cloud/docs   # 401: the API answers and wants a DPoP proof
kubectl -n harper-pad-sync-system port-forward deploy/harper-pad-sync 9102 &
curl -i http://127.0.0.1:9102/readyz                   # 200 when PostgreSQL is reachable; /healthz and /metrics are there too
```

## Browser origins (CORS)

`CORS_ALLOWED_ORIGINS` in `sync-deployment.yaml` lists the browser origins that may call the API: exact, comma-separated, no trailing
slash, never `*`. It holds the Pages site, `https://harper.portableinfo.cloud`, and the desktop window's origin: `wails://localhost` on Linux and macOS,
`http://wails.localhost` on Windows. Empty allows none, and then neither the web app nor the
desktop app can sync, because the browser blocks the call (the service itself is fine, and `curl` works).

The desktop app's window presents its own origin. Run the app once against the server, then read the origin the service rejected (it is
logged once per origin) and add it to the list:

```sh
kubectl -n harper-pad-sync-system logs deploy/harper-pad-sync | grep -i cors
```

## Database owner

The schema is applied by the Job `harper-pad-migrate` (`migrate-job.yaml`), the only user of the `harper_admin` certificate. A new image recreates the Job. The sync Deployment uses `Recreate`, so its old pod stops before the new one starts, and the new pod stays unready until the migrations are applied: sync is down for that time. The admin UI waits the same way.

`harper_admin` owns the database and runs the migrations (`harper-pad-migrate` connects as it); `harper_sync` and `harper_ui` (the admin UI, which the internet can reach) are plain login roles that only
the migrations' grants give rights to. `postgres-cluster.yaml` sets this for a new cluster with `initdb.owner`, which runs only once, and
`postgres-database.yaml` is a CloudNativePG `Database` resource whose `owner` is reconciled continuously (it maps to
`ALTER DATABASE ... OWNER TO`), so an existing cluster follows the file without being recreated. `databaseReclaimPolicy: retain` means
deleting that object never drops the database.

CloudNativePG manages the database, not its content (its documentation: "it does not manage database content beyond extensions and schemas
(e.g., tables)"), so tables that were created while `harper_sync` was the owner keep that owner, and `harper-pad-admin` cannot alter them.
To check, as the postgres user inside the pod (superuser access from outside is off):

```sh
kubectl -n harper-pad-system get database harper-pad-db-harper        # APPLIED should be true
kubectl -n harper-pad-system exec harper-pad-db-1 -c postgres -- psql -d harper -c "select schemaname, tablename, tableowner from pg_tables where schemaname = 'public'"
```

If some tables are owned by `harper_sync`, move them:

```sh
kubectl -n harper-pad-system exec harper-pad-db-1 -c postgres -- psql -d harper -c "REASSIGN OWNED BY harper_sync TO harper_admin"
```

then check that `harper-pad-migrate` completed without an error (`kubectl -n harper-pad-system logs job/harper-pad-migrate`) and that
`harper-pad-sync` becomes ready. A Job that already completed does not run again: after a reset, delete it (`kubectl -n harper-pad-system delete job harper-pad-migrate`, an `ops` grant) and Flux recreates it on the next reconcile. A database you do not need to keep can instead be deleted and left for the controller to create again: there
are no backups on purpose, because every device keeps a full copy of its drafts and Sync all repopulates an empty server, but every device
token goes with it and each device has to enroll again.
