#!/usr/bin/env bash
# Prints "<repo> <tag> <signature tag>" for a wanted mirror entry: the tag of the cosign signature of its upstream digest (sha256-<hex>.sig),
# or "-" when the upstream cannot be read. The mirror workflow signs every copy, so the signature in zot is what says the copy was made by it:
# a tag in zot proves nothing, because zot's pull-through cache creates it when anything pulls the image (a Trivy scan through zot does).
# Usage: mirror-signature-tag.sh <registry>/<path> <tag|sha256-HEX>
set -uo pipefail

repo="${1:?usage: mirror-signature-tag.sh <registry>/<path> <tag>}"
tag="${2:?usage: mirror-signature-tag.sh <registry>/<path> <tag>}"

if [[ "${tag}" == sha256-* ]]; then
  ref="${repo}@sha256:${tag#sha256-}"
else
  ref="${repo}:${tag}"
fi

raw="$(mktemp)"
trap 'rm -f "${raw}"' EXIT
# the digest of the raw manifest is the digest of the image, index or chart
if skopeo inspect --raw --retry-times 3 "docker://${ref}" > "${raw}" 2> /dev/null < /dev/null && [[ -s "${raw}" ]]; then
  echo "${repo} ${tag} sha256-$(sha256sum "${raw}" | cut -d' ' -f1).sig"
else
  echo "${repo} ${tag} -"
fi
