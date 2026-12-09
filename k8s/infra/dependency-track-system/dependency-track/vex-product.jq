# Argument: $purl, a project PURL. Output: [product, image] as a TSV row.
#   image   = the repository the project was scanned from, e.g. ghcr.io/fluxcd/source-controller
#   product = pkg:oci/<name>?repository_url=<image>, the PURL without version and arch
# Projects scanned before zot served the registry host names have the zot cache path name first in the repository.
{
  "ghcr-cache": "ghcr.io", "ghcr-private": "ghcr.io", "docker-hub-cache": "mirror.gcr.io", "gcr-cache": "gcr.io",
  "quay-cache": "quay.io", "k8s-cache": "registry.k8s.io", "google-ar-cache": "us-docker.pkg.dev"
} as $registry
| $purl | split("?") as [$base, $query]
| ($query | split("&") | map(split("=") | {(.[0]): .[1]}) | add.repository_url | split("%2F")) as $path
| ($path | .[0] |= ($registry[.] // .) | join("/")) as $image
| ($base | split("@")[0]) as $name
| ["\($name)?repository_url=\($image | split("/") | join("%2F"))", $image]
| @tsv
