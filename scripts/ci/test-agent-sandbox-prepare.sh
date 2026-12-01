#!/usr/bin/env bash
# Tests of .agent-sandbox/prepare (the agent-sandbox hook) with stub omnictl and kubectl: what it asks Omni for, and that it
# refuses, fail closed, when the minted token could do more than read. Run it locally; no cluster or Omni needed.
set -euo pipefail

root="$(git -C "$(dirname "${BASH_SOURCE[0]}")" rev-parse --show-toplevel)"
hook="$root/.agent-sandbox/prepare"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin" "$tmp/run/vm-files"
export AGENT_SANDBOX_RUN_DIR="$tmp/run" AGENT_SANDBOX_FILES="$tmp/run/vm-files" STUB_LOG="$tmp/omnictl.log"
fails=0

ok() { echo "ok   $1"; }
bad() {
    echo "FAIL $1"
    fails=$((fails + 1))
}

cat >"$tmp/bin/omnictl" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$STUB_LOG"
out="${*: -1}"
printf 'apiVersion: v1\nkind: Config\n' >"$out"
STUB
cat >"$tmp/bin/kubectl" <<'STUB'
#!/usr/bin/env bash
case "$*" in
*"auth can-i"*)
    [[ -n "${STUB_NO_ANSWER:-}" ]] && exit 1
    echo "${STUB_CAN:-no}"
    [[ "${STUB_CAN:-no}" == yes ]]
    ;;
*"config view"*) printf 'https://acme.kubernetes.eu.omni.example.io:443' ;;
esac
STUB
chmod +x "$tmp/bin/omnictl" "$tmp/bin/kubectl"
export PATH="$tmp/bin:$PATH"

reset_run() {
    rm -f "$tmp/run/vm-files/kubeconfig" "$tmp/run/extra-domains" "$tmp/run/vm.env" "$STUB_LOG"
    : >"$tmp/run/extra-domains"
    : >"$tmp/run/vm.env"
    : >"$STUB_LOG"
}
run_hook() { bash "$hook" 2>&1 || true; }

reset_run
out="$(run_hook)"
if grep -q -- '--groups claude-sandbox' "$STUB_LOG" && grep -q -- '--ttl 8h' "$STUB_LOG" && grep -q -- '-c homeserver' "$STUB_LOG" &&
    ! grep -q system:masters "$STUB_LOG"; then
    ok "omnictl gets the read-only group, the cluster and a short ttl, never system:masters"
else bad "omnictl arguments: $(cat "$STUB_LOG")"; fi
if [[ -s "$tmp/run/vm-files/kubeconfig" ]]; then ok "kubeconfig is written for the VM"; else bad "kubeconfig missing: $out"; fi
if [[ "$(cat "$tmp/run/extra-domains")" == acme.kubernetes.eu.omni.example.io ]]; then
    ok "the Kubernetes API host is added as an allowed domain"
else bad "extra-domains: $(cat "$tmp/run/extra-domains")"; fi
if [[ "$(cat "$tmp/run/vm.env")" == KUBECONFIG=/etc/agent-sandbox/kubeconfig ]]; then
    ok "KUBECONFIG points at the mounted file"
else bad "vm.env: $(cat "$tmp/run/vm.env")"; fi

reset_run
out="$(STUB_CAN=yes run_hook)"
if [[ "$out" == *"refusing to start"* && ! -e "$tmp/run/vm-files/kubeconfig" ]]; then
    ok "a token that can do too much is refused and its kubeconfig deleted"
else bad "permissive token was not refused: $out"; fi
if bash -c "STUB_CAN=yes bash '$hook'" >/dev/null 2>&1; then bad "the hook must exit non-zero when refusing"; else ok "the hook exits non-zero when refusing"; fi

reset_run
out="$(STUB_NO_ANSWER=1 run_hook)"
if [[ "$out" == *"refusing to start"* && ! -e "$tmp/run/vm-files/kubeconfig" ]]; then
    ok "no answer from the API server is refused too (fail closed)"
else bad "unanswered check was not refused: $out"; fi

reset_run
out="$(AGENT_SANDBOX_NO_CLUSTER=1 run_hook)"
if [[ ! -s "$STUB_LOG" && ! -e "$tmp/run/vm-files/kubeconfig" && ! -s "$tmp/run/vm.env" && "$out" == *skipped* ]]; then
    ok "AGENT_SANDBOX_NO_CLUSTER=1 skips everything"
else bad "skip did not skip: $out"; fi

if ((fails == 0)); then
    echo "all passed"
else
    echo "$fails failed"
    exit 1
fi
