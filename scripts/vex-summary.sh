#!/usr/bin/env bash
# Prints a Markdown summary of the vex/pkg/oci changes in the working tree against HEAD, for the pull request body:
# one row per image with the statements added and removed and whether the scanned digest changed.
# A statement that changes (status, justification, products, text) counts as one removed and one added.
set -euo pipefail
export LC_ALL=C

DOCS=vex/pkg/oci
LIMIT=6

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# the statements of a document, one canonical JSON object per line
statements() { jq -S -c '.statements[]?' 2>/dev/null | sort -u || true; }
names() { jq -r '.vulnerability.name' 2>/dev/null | sort -u || true; }
short() { sed -E 's/^.*@sha256:(.{12}).*$/\1/'; }
list() {
  local n out
  n=$(grep -c . <<< "$1" || true)
  out=$(head -n "$LIMIT" <<< "$1" | paste -sd, - | sed 's/,/, /g')
  if [ "$n" -gt "$LIMIT" ]; then printf '%s (+%s more)' "$out" $((n - LIMIT)); else printf '%s' "$out"; fi
}

images=$(git status --porcelain --untracked-files=all -- "$DOCS" | sed -E 's/^.{3}//' | grep -E '/oci\.(openvex|images)\.json$' | xargs -r -n1 dirname | sort -u)
[ -n "$images" ] || exit 0

rows=""
total_added=0
total_removed=0
while IFS= read -r dir; do
  old=$(git show "HEAD:$dir/oci.openvex.json" 2>/dev/null | statements || true)
  new=$( [ -f "$dir/oci.openvex.json" ] && statements < "$dir/oci.openvex.json" || true)
  added=$(comm -13 <(echo "$old") <(echo "$new") | grep . || true)
  removed=$(comm -23 <(echo "$old") <(echo "$new") | grep . || true)
  a=$(grep -c . <<< "$added" || true)
  r=$(grep -c . <<< "$removed" || true)
  total_added=$((total_added + a))
  total_removed=$((total_removed + r))

  old_digest=$(git show "HEAD:$dir/oci.images.json" 2>/dev/null | jq -r '.[]' | short | paste -sd, - || true)
  new_digest=$( [ -f "$dir/oci.images.json" ] && jq -r '.[]' "$dir/oci.images.json" | short | paste -sd, - || true)
  if [ "$old_digest" = "$new_digest" ]; then digest="unchanged"
  elif [ -z "$new_digest" ]; then digest="\`${old_digest}\` removed"
  elif [ -z "$old_digest" ]; then digest="\`${new_digest}\` new"
  else digest="\`${old_digest}\` to \`${new_digest}\`"
  fi

  rows+="| \`${dir#"$DOCS"/}\` | $a | $r | $digest | $(list "$(names <<< "$removed")") | $(list "$(names <<< "$added")") |"$'\n'
done <<< "$images"

printf '%s statements added and %s removed in %s images.\n\n' "$total_added" "$total_removed" "$(grep -c . <<< "$images")"
printf '| Image | Added | Removed | Scanned digest | Removed CVEs | Added CVEs |\n| --- | ---: | ---: | --- | --- | --- |\n%s' "$rows"
