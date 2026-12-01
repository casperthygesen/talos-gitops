#!/usr/bin/env bash
# Delete the kind cluster of up.sh. See lib.sh for KIND_RUNTIME and KIND_NAME.
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"
# shellcheck source=scripts/kind/lib.sh
. scripts/kind/lib.sh

kindctl delete cluster --name "${KIND_NAME}"
rm -f "${KUBECONFIG}"
