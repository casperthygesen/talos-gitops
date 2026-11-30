#!/usr/bin/env bash
# Usage: govulncheck-comment.sh <image ref> <out.md>
# Runs govulncheck (binary mode) on the image entrypoint and writes a Markdown section for the scan comment.
# The binary is only read, never run. Empty out.md if the entrypoint is not a Go binary; non-zero exit if govulncheck cannot run.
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

# -format json exits 0 even with findings
govulncheck -mode=binary -format json "$work/$path" > "$work/govulncheck.json"
jq -rs -f "$here/govulncheck-comment.jq" "$work/govulncheck.json" > "$out"
