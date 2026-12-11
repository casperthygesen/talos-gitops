# ingress-tunnel-system

cloudflared for the Cloudflare tunnel, in the edge zone. It dials out and forwards every public hostname to Traefik (`http://traefik.ingress-system.svc:80`); no other namespace holds the tunnel token.

The token is the SOPS Secret `cloudflared-tunnel-token` (key `token`, `cloudflared-tunnel-token.enc.yaml`; command: "Secrets (SOPS)" in the root `readme.md`). Without it the pods stay in `CreateContainerConfigError`; this Kustomization does not wait for them, so nothing else is held back.

Each public hostname is added in the tunnel's **Public hostname** tab with service `HTTP` `traefik.ingress-system.svc:80`. The hostnames in use are described where they are routed: `k8s/infra/flux-system/README.md`, `k8s/infra/dependency-track-system/README.md` and `k8s/apps/harper-pad/README.md`.
