---
name: flux-schema
description: Validate Kubernetes manifests, kustomize directories and Flux resources against JSON schemas with the flux-schema CLI. Use after editing anything under k8s/, before committing or opening a PR, and when a Deployment, CiliumNetworkPolicy, PodMonitor, Certificate or other CRD is written or changed.
---

# Validate with flux-schema

Do this instead of eyeballing YAML. It catches wrong field names, indentation and missing required fields offline from the cluster.

```sh
scripts/validate.sh k8s/apps/<app>          # the repo wrapper: uses .fluxschema.yml (schema locations and skip rules)
flux-schema validate k8s/apps/<app> -v      # same, with the repo config picked up from the working directory
```

- A directory with a `kustomization.yaml` is built first, so validate the directory, not single files.
- Without the repo config, name the catalogs yourself:
  `flux-schema validate <path> --schema-location default --schema-location ecosystem --schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.Kind}}_{{.Version}}.json'`
- Catalogs and hosts: `default` (Kubernetes and Flux, from `raw.githubusercontent.com`), `ecosystem` (CNCF CRDs such as Cilium, cert-manager and the Prometheus operator, from `schemas.fluxoperator.dev`), and the community datree catalog (`raw.githubusercontent.com`).
- `schema not found` means no catalog has the kind: add a schema location or a skip rule in `.fluxschema.yml`, do not drop the resource.
- `schema load error` with `Bad Gateway` or `not in this command's allowed_domains` is the egress policy blocking a schema host, not a manifest problem. Name the host to the user.
- Fix what it reports in the manifest. Do not add `--skip-kind` or `skipMissingSchemas` to make a run pass.
