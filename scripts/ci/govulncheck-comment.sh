#!/usr/bin/env bash
# Usage: govulncheck-comment.sh <image ref> <out.md>
# Runs govulncheck (binary mode, in a Go container) on the image entrypoint and writes a Markdown section for the scan comment.
# The binary is only read, never run. Empty out.md if the entrypoint is not a Go binary; non-zero exit if govulncheck cannot run.
set -euo pipefail
# GO_IMAGE: image with go; GOVULNCHECK_VERSION: e.g. v1.10.0. Needs crane, jq, tar and podman.
: "${GO_IMAGE:?}" "${GOVULNCHECK_VERSION:?}"
[ $# -eq 2 ] || { echo "usage: govulncheck-comment.sh <image> <out.md>" >&2; exit 2; }
image=$1 out=$2
here=$(dirname "$0")
: > "$out"
work=$(mktemp -d "${TMPDIR:-/tmp}/govulncheck.XXXXXX")
trap 'rm -rf "$work"' EXIT
chmod 755 "$work" # a podman that runs as another user (a sandbox) must read it

entry=$(crane config "$image" | jq -r '.config.Entrypoint[0] // empty')
case "$entry" in
  /*) ;;
  *) echo "entrypoint '${entry}' is not an absolute path; skipping" >&2; exit 0 ;;
esac
path=${entry#/}
crane export "$image" - | tar -x -C "$work" "$path" 2> /dev/null || { echo "$entry is not in the image archive; skipping" >&2; exit 0; }
[ -f "$work/$path" ] || { echo "$entry is not a regular file; skipping" >&2; exit 0; }
# exit 10 from the container: not a Go binary. -format json exits 0 even with findings.
rc=0
podman run --rm -v "$work/$path:/target:ro" -e "V=$GOVULNCHECK_VERSION" -e GOTOOLCHAIN=local "$GO_IMAGE" sh -c '
  go version -m /target > /dev/null 2>&1 || exit 10
  CGO_ENABLED=0 GOBIN=/tmp/bin go install "golang.org/x/vuln/cmd/govulncheck@$V" >&2
  /tmp/bin/govulncheck -mode=binary -format json /target' > "$work/govulncheck.json" || rc=$?
[ "$rc" -ne 10 ] || { echo "$entry is not a Go binary; skipping" >&2; exit 0; }
[ "$rc" -eq 0 ] || exit "$rc"
jq -rs -f "$here/govulncheck-comment.jq" "$work/govulncheck.json" > "$out"
