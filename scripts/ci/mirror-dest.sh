#!/usr/bin/env bash
# Prints where the mirror copy of an upstream reference lives in the zot of the LAN: <zot>/<cache>/<path>[:tag|@digest]. The cache is the one zot
# serves the registry from (k8s/infra/registry-system/zot/zot.json, patches/11-zot-mirrors.yaml), so nodes find the copy under the name they pull.
# Usage: mirror-dest.sh <registry>/<path>[:tag|@digest]
set -euo pipefail

zot="${ZOT:-192.168.1.240:5000}"
ref="${1:?usage: mirror-dest.sh <registry>/<path>[:tag|@digest]}"
registry="${ref%%/*}"
path="${ref#*/}"

case "${registry}" in
  ghcr.io) cache=ghcr-cache ;;
  quay.io) cache=quay-cache ;;
  gcr.io) cache=gcr-cache ;;
  registry.k8s.io) cache=k8s-cache ;;
  docker.io | index.docker.io | mirror.gcr.io) cache=docker-hub-cache ;;
  us-docker.pkg.dev) cache=google-ar-cache ;;
  *)
    echo "mirror-dest.sh: no zot cache for the registry ${registry}" >&2
    exit 1
    ;;
esac

echo "${zot}/${cache}/${path}"
