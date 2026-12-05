#!/usr/bin/env bash
# Regenerates vex/index.json from the OpenVEX documents under vex/pkg/ (VEX repository spec v0.1,
# https://github.com/aquasecurity/vex-repo-spec). Every product PURL of a document becomes an index entry that points at
# the document, with version, subpath and qualifiers (except repository_url) removed.
set -euo pipefail
# byte order, so the sort does not depend on the locale
export LC_ALL=C

cd "$(dirname "${BASH_SOURCE[0]}")/../vex"

now="$(date -u +%FT%TZ)"
# an unchanged package list keeps its updated_at, so a rerun leaves index.json untouched
old=$(cat index.json 2>/dev/null || echo '{}')
files=$(find pkg -type f -name '*.openvex.json' | sort)

if [ -z "$files" ]; then
  jq -n --arg now "$now" '{updated_at: $now, packages: []}' > index.json
  exit 0
fi

for f in $files; do
  jq --arg f "$f" '
    def strip:
      sub("#.*$"; "")
      | capture("^(?<base>[^@?]*)(@[^?]*)?(?<q>\\?.*)?$")
      | .base + ((.q // "") | [scan("repository_url=[^&]*")] | if length > 0 then "?" + .[0] else "" end);
    [.statements[].products[] | {id: ((."@id" // .identifiers.purl) | strip), location: $f}]' "$f"
done | jq -s --arg now "$now" --argjson old "$old" '
  # when several documents list the same bare PURL, the first path in byte order is kept
  (add | sort_by(.id, .location) | unique_by(.id)) as $packages
  | {updated_at: (if $packages == $old.packages then $old.updated_at else $now end), packages: $packages}' > index.json
