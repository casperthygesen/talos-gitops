#!/usr/bin/env bash
# Smoke tests of a runner image variant (light, bootc, ci or docker): every tool the workflows call starts, the runner is complete, and
# skopeo copies what the mirror needs. Runs as the runner user during the image build (Dockerfile stages smoke-<variant>). It
# needs no network and no container runtime. Prints every failure, then exits non-zero.
# Usage: smoke-test.sh light|bootc|ci|docker
# shellcheck disable=SC2016,SC2086 # bash -c scripts are single-quoted on purpose; the version flags are split on purpose
set -uo pipefail

variant="${1:?usage: smoke-test.sh light|bootc|ci|docker}"
case "${variant}" in
  light | bootc | ci | docker) ;;
  *)
    echo "unknown variant ${variant}" >&2
    exit 2
    ;;
esac
# is <variant>...: the image under test is one of them
is() {
  local v
  for v in "$@"; do
    [[ "${v}" == "${variant}" ]] && return 0
    # docker is ci plus the daemon
    [[ "${v}" == ci && "${variant}" == docker ]] && return 0
  done
  return 1
}

failed=0
fail() {
  echo "FAIL: $*" >&2
  failed=1
}
pass() { echo "ok:   $*"; }

# check <description> <command...>: the command succeeds
check() {
  local what="$1"
  shift
  if out="$("$@" 2>&1)"; then
    pass "${what}"
  else
    fail "${what}: ${out:0:600}"
  fi
}

# version <tool> [flag...]: the tool resolves on PATH and answers one of the usual version flags
version() {
  local tool="$1" flag
  shift
  if ! command -v "${tool}" > /dev/null; then
    fail "${tool} is not on PATH"
    return
  fi
  for flag in "$@" --version "version --client" version -version -V -v; do
    if "${tool}" ${flag} > /dev/null 2>&1; then
      pass "${tool} ${flag}"
      return
    fi
  done
  fail "${tool} answers no version flag"
}

# --- the image itself
check "Ubuntu 24.04" grep -q 'VERSION_ID="24.04"' /etc/os-release
check "user runner is uid 1001 in group docker" bash -c '[[ "$(id -u)" == 1001 ]] && id -nG | tr " " "\n" | grep -qx docker'
check "runner has passwordless sudo" sudo -n true
check "HOME is /home/runner" test "${HOME}" = /home/runner
check "ImageOS is ubuntu24" test "${ImageOS:-}" = ubuntu24

# --- the runner and its hooks
check "runner listener starts" /home/runner/bin/Runner.Listener --version
check "run.sh exists" test -x /home/runner/run.sh
for node in node20 node24; do
  check "bundled ${node}" "/home/runner/externals/${node}/bin/node" --version
  check "bundled ${node} has no npm" test ! -e "/home/runner/externals/${node}/lib/node_modules"
done
check "k8s hook" test -f /home/runner/k8s/index.js
check "k8s-novolume hook" test -f /home/runner/k8s-novolume/index.js
check "Runner.Worker.dll is writable by runner (use-cache-server)" test -w /home/runner/bin/Runner.Worker.dll
check "use-cache-server is executable" test -x /usr/local/bin/use-cache-server
check "libatomic1 for Node 25+" bash -c 'ldconfig -p | grep -q libatomic.so.1'

check "docker config" jq -e '.auths' /home/runner/.docker/config.json
if is ci; then
  # the Docker client
  version docker
  check "docker buildx" docker buildx version
else
  check "no docker client in ${variant}" test ! -e /usr/local/bin/docker
fi
if is docker; then
  # the daemon github-runner-bootc starts in the runner container, with what it needs to run containers
  version dockerd
  version containerd
  version runc
  check "docker-proxy and docker-init" bash -c 'test -x /usr/local/bin/docker-proxy && test -x /usr/local/bin/docker-init'
else
  check "no Docker daemon in ${variant}" test ! -e /usr/local/bin/dockerd
fi

# --- tools of the common layer
for tool in git curl jq unzip ps sudo; do
  version "${tool}"
done
check "git is not older than 2.40" bash -c '[[ "$(printf "%s\n2.40.0\n" "$(git version | cut -d" " -f3)" | sort -V | head -n 1)" == 2.40.0 ]]'
# git only recommends openssh-client, which --no-install-recommends skips; workflows generate keys and open SSH sessions with it
check "ssh and ssh-keygen" bash -c 'ssh -V && ssh-keygen -t ed25519 -N "" -f "$(mktemp -u)" > /dev/null'
check "xz decompresses" bash -c 'echo ok | xz | xz -d | grep -qx ok'
check "git comes from the Git Maintainers PPA" bash -c "dpkg-query -W -f='\${Version}' git | grep -q ppa"
check "no software-properties-common (only the PPA files are copied)" test ! -e /usr/bin/add-apt-repository
check "sudo apt-get works (workflows install packages)" sudo apt-get --version

# --- podman and the tools around it
if is bootc ci; then
  version podman
  version buildah
  version skopeo
  check "podman storage config" grep -q mount_program /etc/containers/storage.conf
  check "subuid of runner" grep -q '^runner:100000:65536$' /etc/subuid
else
  check "no podman in ${variant}" test ! -e /usr/bin/podman
fi

# --- apt tools of the variants
if is bootc; then
  for tool in python3 rsync envsubst dig socat sqlite3 qemu-img qemu-system-x86_64; do version "${tool}"; done
  check "python3 has PyYAML" python3 -c 'import yaml'
fi
if is ci; then
  for tool in python3 make wget tree rsync envsubst dig shellcheck file; do version "${tool}"; done
  check "python3 has PyYAML" python3 -c 'import yaml'
fi

# --- mise and its tools
version mise
version gh
if is bootc; then
  for tool in crane trivy; do version "${tool}"; done
  check "gcrane and krane are not shipped" bash -c '! command -v gcrane && ! command -v krane'
fi
if is ci; then
  check "mise: every tool installed" bash -c "mise ls --json | jq -e '[.[][]] | length > 0 and all(.installed)'"
  # the binary of each tool, by the name of its package
  for tool in yq kubeconform flux-schema kustomize kubectl helm flux flux-operator cilium actionlint yamllint talosctl kind sops \
    hadolint crane cosign oras polaris trivy copa charts-syncer uv; do
    version "${tool}"
  done
  check "yamllint runs" bash -c 'echo "a: 1" | yamllint -d relaxed -'
  check "yq runs" bash -c 'echo "a: 1" | yq ".a" | grep -qx 1'
  check "kustomize builds" bash -c 'd="$(mktemp -d)" && printf "resources: []\n" > "${d}/kustomization.yaml" && kustomize build "${d}" > /dev/null'
  check "helm templates" bash -c 'd="$(mktemp -d)" && helm create "${d}/c" > /dev/null && helm template "${d}/c" | grep -q "kind: Deployment"'
fi

# --- skopeo copies an OCI index with an artifactType (the apt skopeo 1.13.3 cannot): the mirror relies on it
oci="$(mktemp -d)"
trap 'rm -rf "${oci}"' EXIT
skopeo_oci() {
  local src="${oci}/src" blobs="${oci}/src/blobs/sha256" sha
  mkdir -p "${blobs}"
  put() {
    sha="$(sha256sum "$1" | cut -d' ' -f1)"
    cp "$1" "${blobs}/${sha}"
    echo "${sha}"
  }
  printf '{}' > "${oci}/empty.json"
  local empty
  empty="$(put "${oci}/empty.json")"
  printf 'layer' > "${oci}/layer.txt"
  local layer
  layer="$(put "${oci}/layer.txt")"
  jq -nc --arg e "${empty}" --arg l "${layer}" '{schemaVersion: 2, mediaType: "application/vnd.oci.image.manifest.v1+json", artifactType: "application/vnd.example.sbom", config: {mediaType: "application/vnd.oci.empty.v1+json", digest: ("sha256:" + $e), size: 2}, layers: [{mediaType: "application/vnd.example.layer", digest: ("sha256:" + $l), size: 5}]}' > "${oci}/manifest.json"
  local mf msize
  mf="$(put "${oci}/manifest.json")"
  msize="$(stat -c %s "${oci}/manifest.json")"
  jq -nc --arg m "${mf}" --argjson s "${msize}" '{schemaVersion: 2, mediaType: "application/vnd.oci.image.index.v1+json", manifests: [{mediaType: "application/vnd.oci.image.manifest.v1+json", artifactType: "application/vnd.example.sbom", digest: ("sha256:" + $m), size: $s, platform: {architecture: "amd64", os: "linux"}}]}' > "${oci}/index.json"
  local idx
  idx="$(put "${oci}/index.json")"
  jq -nc --arg i "${idx}" --argjson s "$(stat -c %s "${oci}/index.json")" '{schemaVersion: 2, manifests: [{mediaType: "application/vnd.oci.image.index.v1+json", digest: ("sha256:" + $i), size: $s, annotations: {"org.opencontainers.image.ref.name": "t"}}]}' > "${src}/index.json"
  printf '{"imageLayoutVersion":"1.0.0"}' > "${src}/oci-layout"
  skopeo copy --all --preserve-digests "oci:${src}:t" "oci:${oci}/dst:t" &&
    [[ "$(jq -r '.manifests[0].digest' "${oci}/dst/index.json")" == "sha256:${idx}" ]]
}
if is bootc ci; then
  check "skopeo copies an OCI index with an artifactType, digests preserved" skopeo_oci
fi

if ((failed)); then
  echo "smoke tests failed" >&2
  exit 1
fi
echo "smoke tests passed"
