#!/usr/bin/env bash
# Copies one image of the mirror list to the mirror with its digest and signs the copy: copy.sh <registry>/<repository> <tag or digest>
# Needs DEST (the mirror repository), REGISTRIES_D (skopeo's registries.d directory), KEY_FILE and PASS_FILE (the cosign key and its password).
set -uo pipefail
repo="$1" tag="$2"
if [[ "${tag}" == sha256:* ]]; then ref="${repo}@${tag}"; else ref="${repo}:${tag}"; fi
# the output of the parallel copies is printed per image, so the logs do not mix
if out="$(skopeo --registries.d "${REGISTRIES_D}" copy --all --preserve-digests --retry-times 3 \
  --sign-by-sigstore-private-key "${KEY_FILE}" --sign-passphrase-file "${PASS_FILE}" \
  "docker://${ref}" "docker://${DEST}/${ref}" 2>&1)"; then
  printf '::group::copied %s\n%s\n::endgroup::\n' "${ref}" "${out}"
else
  printf '::group::failed %s\n%s\n::endgroup::\n::error::copying %s failed\n' "${ref}" "${out}" "${ref}"
  exit 1
fi
