#!/usr/bin/env bash
# Writes pending.txt: the entries of a skopeo sync yaml that are not, or not fully, in the mirror, one "<registry>/<repository> <tag>" per line.
# An entry is in the mirror when its repository has the tag and the signature of that image (the tag sha256-<digest>.sig).
# Needs LIST (the yaml) and DEST (the mirror repository); PARALLEL (default 8) is the number of requests at a time.
set -euo pipefail
: "${LIST:?}" "${DEST:?}"
work="$(mktemp -d)"
export DEST work

# <registry>/<repository> <tag> of every entry
# shellcheck disable=SC2016 # a yq expression, not shell
yq -r 'to_entries | .[] | .key as $h | .value.images | to_entries | .[] | .key as $r | .value[] | $h + "/" + $r + " " + .' "${LIST}" | sort -u > "${work}/wanted.txt"

# the tags of every repository in the mirror, an empty list for a repository that is not there yet
# shellcheck disable=SC2016 # the script of bash -c, expanded there
cut -d' ' -f1 "${work}/wanted.txt" | sort -u | xargs -P "${PARALLEL:-8}" -I{} bash -c '
  tags="${work}/tags-${1//\//__}.txt"
  skopeo list-tags "docker://${DEST}/$1" 2> /dev/null | jq -r ".Tags[]" > "${tags}" || : > "${tags}"
' _ {}

check() {
  local repo="$1" tag="$2" tags digest
  tags="${work}/tags-${repo//\//__}.txt"
  if [[ "${tag}" == sha256:* ]]; then
    digest="${tag}"
  else
    grep -qxF -- "${tag}" "${tags}" || { echo "${repo} ${tag}"; return 0; }
    digest="$(skopeo inspect --format '{{.Digest}}' "docker://${DEST}/${repo}:${tag}" 2> /dev/null)" || { echo "${repo} ${tag}"; return 0; }
  fi
  grep -qxF -- "sha256-${digest#sha256:}.sig" "${tags}" || echo "${repo} ${tag}"
}
export -f check

xargs -L1 -P "${PARALLEL:-8}" bash -c 'check "$@"' _ < "${work}/wanted.txt" | sort > pending.txt
echo "$(wc -l < "${work}/wanted.txt") entries, $(wc -l < pending.txt) not in the mirror"
