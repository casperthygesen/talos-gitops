# VEX repository

Our own VEX statements, following the [VEX repository specification](https://github.com/aquasecurity/vex-repo-spec)
and the layout of the [Trivy VEX Hub](https://github.com/aquasecurity/vexhub). Trivy reads it as the repository
`homelab-vexhub` (`k8s/infra/trivy-system/trivy-operator/vex/repository.yaml`), from the `vex-cache` image
(`images/vex-cache`) that contains this directory, and filters the findings of every scan with it.

```text
vex/
├── vex-repository.json     manifest: spec version, update interval, where the archive is
├── index.json              generated: package PURL -> VEX document (scripts/vex-index.sh)
└── pkg/<type>/<namespace>/<name>/<anything>.openvex.json
```

Documents under `pkg/oci/` are filed by the registry named in the pod spec (`pkg/oci/ghcr.io/<repo>/oci.openvex.json`) and list that PURL and the zot mirror one Trivy reports, without a version, so they hold for every tag; `oci.images.json` next to them lists the scanned digests that CI pulls.

Everything under `pkg/oci/` is generated from the current decisions in Dependency-Track by `k8s/infra/dependency-track-system/dependency-track/vex-export-cronjob.yaml` and rebuilt from scratch on every run; do not edit it by hand.

## Adding a statement

1. For OCI images, record the assessment in Dependency-Track; it is the only path for adding OCI statements. For other
   products, write an [OpenVEX](https://github.com/openvex/spec) document under `pkg/`. Every product needs a PURL.
2. Put all statements of a product into one document: only one document per PURL is distributed.
3. Run `scripts/vex-index.sh` (needs `jq`) and commit `index.json` with the document.

The scan jobs read the `vex-cache` image (`images/vex-cache`), built from this directory and the Trivy VEX hub by
`.github/workflows/scan-and-vex-cache.yaml`. The workflow runs when `vex/` or the image changes on `main`, and by hand; the Trivy
VEX hub part only changes when it runs. A new statement reaches a scan after that build, plus the next report regeneration
(`scannerReportTTL`).
Statements mark a CVE as `not_affected`, `fixed` or `under_investigation`; Trivy only hides the first two.
