#!/usr/bin/bash
# Checks that the runner image the unit will start (the last Image= of the unit and its drop-ins) has a cosign signature of the images key (cosign/images.pub,
# the key the mirror-signer signs zot's copies with). podman's policy.json cannot do it: containers/image reads legacy .sig signatures, not the cosign 3 bundles
# (OCI referrers) the signer writes. Run before github-runner-image-load.service.
#   VERIFY_MODE=warn     a failed check is logged and the runner starts anyway (the mirror runner: it signs the lists and fills zot, so a refusal there locks the pool)
#   VERIFY_MODE=enforce  a failed check stops the loader, so the runner does not start on an unsigned image
# The marker file (VERIFY_MARKER) exists only while the check passed: the readiness probe of the VM reads it (a failed check, in either mode, shows as Ready=False).
# It is in /run: a tmpfs that is empty at every boot (a marker of the last boot cannot make this one look checked) and that systemd-tmpfiles does not age out, unlike /tmp (10 days)
# and /var/tmp (30 days, and kept across boots).
# Test overrides: VERIFY_COSIGN (a cosign command line instead of the container), VERIFY_PODMAN_ARGS (more podman arguments), UNIT_FILES (the unit and drop-ins), VERIFY_CONF, VERIFY_KEY, VERIFY_CA.
set -uo pipefail

mode="${VERIFY_MODE:-warn}"
conf="${VERIFY_CONF:-/etc/github-runner/verify.conf}"
key="${VERIFY_KEY:-/etc/github-runner/images.pub}"
ca="${VERIFY_CA:-/etc/github-runner/zot-ca.crt}"
marker="${VERIFY_MARKER:-/run/verify-runner-image-ok}"
rm -f "$marker"

fail() {
  echo "verify-runner-image: ${*}" >&2
  if [[ "$mode" == enforce ]]; then
    echo "verify-runner-image: refusing to start the runner (VERIFY_MODE=enforce)" >&2
    exit 1
  fi
  echo "verify-runner-image: WARNING: the runner starts anyway (VERIFY_MODE=warn)" >&2
  exit 0
}

shopt -s nullglob
if [[ -n "${UNIT_FILES:-}" ]]; then
  read -r -a unit_files <<<"$UNIT_FILES"
else
  unit_files=(/usr/share/containers/systemd/github-runner@.container /etc/containers/systemd/github-runner@.container.d/*.conf)
fi
ref="$(sed -n 's/^Image=//p' "${unit_files[@]}" | tail -n 1)"
[[ -n "$ref" ]] || fail "no Image= in the runner unit"
# a tag alone can move: the signature is checked on the digest the unit pins
[[ "$ref" == *@sha256:* ]] || fail "the Image= is not pinned by digest: ${ref}"

if [[ -n "${VERIFY_COSIGN:-}" ]]; then
  read -r -a cmd <<<"$VERIFY_COSIGN"
else
  # shellcheck source=/dev/null
  source "$conf" || fail "cannot read ${conf}"
  # the verifier is a confined container (unlike the privileged runner): z relabels the two files so that it can read them under SELinux
  read -r -a extra <<<"${VERIFY_PODMAN_ARGS:-}"
  cmd=(podman run --rm --pull=missing "${extra[@]}" --entrypoint /usr/local/bin/cosign
    -e HOME=/tmp -e SSL_CERT_DIR=/etc/zot-ca:/etc/ssl/certs --tmpfs /tmp
    -v "${key}:/images.pub:ro,z" -v "${ca}:/etc/zot-ca/ca.crt:ro,z" "$VERIFIER_IMAGE")
  key=/images.pub
fi

if out="$("${cmd[@]}" verify --key "$key" --insecure-ignore-tlog "$ref" 2>&1)"; then
  echo "verify-runner-image: ${ref} is signed with the images key"
  touch "$marker"
  # the guest agent runs the probe's command in a confined domain that may read only files with this label (KubeVirt, liveness and readiness probes)
  chcon -t virt_qemu_ga_exec_t "$marker" 2>/dev/null || true
else
  fail "${ref} has no signature of the images key: $(tail -n 1 <<<"$out")"
fi
