# Registry delete page

Deletes one tag in zot. A zot tag can be created once and never replaced (the `mirror` identity may only create, `zot.json`), so a stale tag stays until it is deleted; a deleted tag can be created again by `mirror-images`. Two pods in two namespaces, so that the exposed one holds nothing worth stealing:

| | Page (`registry-admin`) | API (`registry-admin-api`) |
|---|---|---|
| Namespace | `registry-admin-ui-system` (`k8s/apps/registry-admin-ui-system/`), zone `edge` | `registry-admin-system` (this directory), zone `core` |
| Exposed | Omni exposer only: no LoadBalancer, no `claude-rc` (`Service/registry-admin`, port 50104, prefix `registryadmin`) | never: a ClusterIP Service that only the page's pod reaches |
| Holds | the HTML and a forward of three requests | the zot client certificate (`zot-client-registry-admin`), a ServiceAccount token, the right to list pods |
| Egress | DNS and the API pod, port 8080 | DNS, zot (5000), the API server |

A break-in to the page gets the narrow API below, not the certificate, the token or a free hand on zot: the API checks the grant, the csrf value and every guard on each request itself. The page's network policy names the one pod it reaches, which keeps it inside the `edge` rules (no route to the API server, no ServiceAccount token).

The Registry page links to the page when it is opened through Omni.

| Request (to the page, forwarded to the API) | Answer |
|---|---|
| `GET /` | the page (`registry-admin-ui-system/index.html`, served by the page itself): the grant, a repository field, its tags with a Delete button each |
| `GET /api/v1/status` | `active`, `expires_at` and the `csrf` value |
| `GET /api/v1/tags?repo=` | the tags of a repository (cosign tags left out) and whether a pod uses each |
| `POST /api/v1/delete` | `{repo, tag, csrf}`: deletes the tag |
| `GET /healthz` | `ok` |

- **Unlock.** The Elevate page's tier `registry` (15 minutes at most, namespace `registry-admin-system`) creates the ServiceAccount `claude-elevate-registry`; its `expires-at` annotation is the grant. The API reads that one ServiceAccount (`Role/registry-admin-api`) on every request and refuses a delete with no grant or an expired one. The token the Elevate page writes for it gives Claude no rights (`ClusterRole/claude-registry` has no rules; the admission policy `claude-registry-no-rights` refuses any rule).
- **Guards.** The repository must be under a mirrored registry (`docker.io`, `mirror.gcr.io`, `ghcr.io`, `gcr.io`, `quay.io`, `registry.k8s.io`, `us-docker.pkg.dev`); a cosign tag (`sha256-<digest>.sig|.att|.sbom`) and a digest are refused; a tag whose `<repository>:<tag>` is the image of a container, init container or ephemeral container (spec and status, a short name read as `docker.io/library/<name>`, no tag as `latest`, `docker.io/<path>` and `mirror.gcr.io/<path>` as one) in a fresh pod list from the API server (`ClusterRole/registry-admin-pods`: list pods) is refused, and so is any delete when that list cannot be read or is empty. A POST must carry the `csrf` value from the status, as on the Elevate page, and requests are handled one at a time. The page forwards a request once: a delete is never retried.
- **Identity.** The API mounts the client certificate `zot-client-registry-admin` (cert-manager, ClusterIssuer `zot-client`, CN `registry-admin`), which zot maps to `read` and `delete`. It is the only holder, and no other workload is in the namespace. The API checks zot's server certificate against the internal root CA (`ConfigMap/portableinfo-internal-ca-bundle`). Deletes are log lines (`deleted`, with the grant's expiry) and count in `registry_admin_requests{action}`; who clicked is not recorded.
- **Reach.** Only the page's pod reaches the API (network policy `registry-admin-api`: one port, from `registry-admin-ui-system`); VMSingle reaches the metrics ports. The page to the API is plain HTTP inside the cluster and is not authenticated beyond that policy: the API's own checks are the boundary.
- **Which repositories.** zot applies only the longest matching repository policy, so a repository with a policy of its own (`ghcr.io/aquasecurity/trivy-db`, `trivy-java-db`, `ghcr.io/casperthygesen/manifests/**`, `buildcache/**`, `pr/**`) does not give `registry-admin` the delete right; the page shows zot's refusal.
