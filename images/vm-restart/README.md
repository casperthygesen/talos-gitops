# vm-restart

Restarts KubeVirt VMs of an allowlist when a person signs the request with a passkey. One static Go binary, no third-party dependency. The buttons
are on the Update VMs page (`k8s/apps/agents-helpers/vm-upgrade/`), which forwards the calls to this service over SPIRE mTLS.

| Setting | Meaning |
|---|---|
| `VMS` | `alias=namespace/name,...`: the VMs that may be restarted; the alias is the name the Update VMs page uses |
| `ORIGIN` | the https origin of the Update VMs page; the passkey is bound to its host name |
| `KEYS_FILE` | PEM public keys of the trusted passkeys (default `/etc/vm-restart/keys.pem`); none enrolled refuses every restart |
| `LISTEN_ADDR` | must be on `127.0.0.1`: only the Envoy sidecar reaches it (default `127.0.0.1:8081`) |
| `HEALTH_ADDR` | `/healthz` (default `:9105`) |

- `GET /api/v1/restart/vms` the state of each VM (and whether a passkey is enrolled). The page that creates a passkey is the Update VMs page's own (`/enroll` there).
- `POST /api/v1/vms/<alias>/restart` needs the header `X-Requested-With: vm-restart` and a fresh passkey assertion over the alias
  (`passkey.go`: a hash of the alias, a nonce and the time; a nonce is used once). The service calls the KubeVirt `restart` subresource with its own
  ServiceAccount, so a restart needs only that right on those VMs. The used nonces are kept in memory: a restart of the pod forgets them, so a
  captured request could be replayed within its 120 s window.
