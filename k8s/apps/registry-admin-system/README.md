# Registry delete page

The directory `k8s/apps/registry-admin-system/` is its own namespace and Flux Kustomization (`Service/registry-admin`, port 50104, prefix `registryadmin`, Omni exposer only: no LoadBalancer, no `claude-rc`) deletes one tag in zot. The Registry page links to it when it is opened through Omni. A zot tag can be created once and never replaced (the `mirror` identity may only create, `zot.json`), so a stale tag stays until it is deleted; a deleted tag can be created again by `mirror-images`.

| Request | Answer |
|---|---|
| `GET /` | the page (`index.html`): the grant, a repository field, its tags with a Delete button each |
| `GET /api/v1/status` | `active`, `expires_at` and the `csrf` value |
| `GET /api/v1/tags?repo=` | the tags of a repository (cosign tags left out) and whether a pod uses each |
| `POST /api/v1/delete` | `{repo, tag, csrf}`: deletes the tag |
| `GET /healthz` | `ok` |

- **Unlock.** The Elevate page's tier `registry` (15 minutes at most, namespace `registry-admin-system`) creates the ServiceAccount `claude-elevate-registry`; its `expires-at` annotation is the grant. The pod reads that one ServiceAccount (`Role/registry-admin`) on every request and refuses a delete with no grant or an expired one. The token the Elevate page writes for it gives Claude no rights (`ClusterRole/claude-registry` has no rules; the admission policy `claude-registry-no-rights` refuses any rule).
- **Guards.** The repository must be under a mirrored registry (`docker.io`, `mirror.gcr.io`, `ghcr.io`, `gcr.io`, `quay.io`, `registry.k8s.io`, `us-docker.pkg.dev`); a cosign tag (`sha256-<digest>.sig|.att|.sbom`) and a digest are refused; a tag whose `<repository>:<tag>` is the image of a container, init container or ephemeral container (spec and status, a short name read as `docker.io/library/<name>`, no tag as `latest`, `docker.io/<path>` and `mirror.gcr.io/<path>` as one) in a fresh pod list from the API server (`ClusterRole/registry-admin-pods`: list pods) is refused, and so is any delete when that list cannot be read or is empty. A POST must carry the `csrf` value from the status, as on the Elevate page, and requests are handled one at a time.
- **Identity.** The pod mounts the client certificate `zot-client-registry-admin` (cert-manager, ClusterIssuer `zot-client`, CN `registry-admin`), which zot maps to `read` and `delete`. It is the only holder, and no other workload is in the namespace. The pod checks zot's server certificate against the internal root CA (`ConfigMap/portableinfo-internal-ca-bundle`). Deletes are log lines (`deleted`, with the grant's expiry) and count in `registry_admin_requests{action}`; who clicked is not recorded.
- **Reach.** Only the Omni exposer and VMSingle (its metrics port). Egress: zot (5000) and the API server.
- **Which repositories.** zot applies only the longest matching repository policy, so a repository with a policy of its own (`ghcr.io/aquasecurity/trivy-db`, `trivy-java-db`, `ghcr.io/casperthygesen/manifests/**`, `buildcache/**`, `pr/**`) does not give `registry-admin` the delete right; the page shows zot's refusal.
