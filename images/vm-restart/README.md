# vm-restart

Restarts KubeVirt VMs of an allowlist when a person signs the request with a passkey. One static Go binary, no third-party dependency.

| Setting | Meaning |
|---|---|
| `VMS` | `namespace/name,namespace/name`: the VMs the page lists and may restart |
| `ORIGIN` | the https origin of the page; the passkey is bound to its host name |
| `KEYS_FILE` | PEM public keys of the trusted passkeys (default `/etc/vm-restart/keys.pem`); none enrolled refuses every restart |
| `LISTEN_ADDR` | must be on `127.0.0.1`: only the Envoy sidecar reaches it (default `127.0.0.1:8081`) |
| `HEALTH_ADDR` | `/healthz` (default `:9105`) |

- `GET /` the page (one Restart button per VM), `GET /enroll` creates a passkey and shows its public key, `GET /api/vms` the state of each VM.
- `POST /api/vms/<namespace>/<name>/restart` needs the header `X-Requested-With: vm-restart` and a fresh passkey assertion over the VM
  (`passkey.go`: a hash of the VM, a nonce and the time; a nonce is used once). The service calls the KubeVirt `restart` subresource with its own
  ServiceAccount, so a restart needs only that right on those VMs. The used nonces are kept in memory: a restart of the pod forgets them, so a
  captured request could be replayed within its 120 s window.
