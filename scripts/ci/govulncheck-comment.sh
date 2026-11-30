#!/usr/bin/env bash
# Usage: govulncheck-comment.sh <image ref> <out.md>
# Copies the image's entrypoint out of the registry (read only, never run), and if it is a Go binary runs govulncheck in binary
# mode on it and writes a Markdown section for the scan comment. Writes nothing (empty out.md, exit 0) for an image whose entrypoint
# is not a Go binary; exits non-zero when govulncheck itself cannot run (for example the vulnerability database is unreachable).
# Needs crane, jq, tar and govulncheck on PATH.
set -euo pipefail
[ $# -eq 2 ] || { echo "usage: govulncheck-comment.sh <image> <out.md>" >&2; exit 2; }
image=$1 out=$2
here=$(dirname "$0")
: > "$out"
work=$(mktemp -d "${TMPDIR:-/tmp}/govulncheck.XXXXXX")
trap 'rm -rf "$work"' EXIT

entry=$(crane config "$image" | jq -r '.config.Entrypoint[0] // empty')
case "$entry" in
  /*) ;;
  *) echo "entrypoint '${entry}' is not an absolute path; skipping" >&2; exit 0 ;;
esac
path=${entry#/}
crane export "$image" - | tar -x -C "$work" "$path" 2> /dev/null || { echo "$entry is not in the image archive; skipping" >&2; exit 0; }
[ -f "$work/$path" ] || { echo "$entry is not a regular file; skipping" >&2; exit 0; }
go version -m "$work/$path" > /dev/null 2>&1 || { echo "$entry is not a Go binary; skipping" >&2; exit 0; }

# -format json always exits 0 on findings; a non-zero exit is a real failure
govulncheck -mode=binary -format json "$work/$path" > "$work/govulncheck.json"
jq -rs -f "$here/govulncheck-comment.jq" "$work/govulncheck.json" > "$out"
