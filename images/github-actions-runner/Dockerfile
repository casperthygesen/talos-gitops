# The runner images (targets light, bootc and ci), built on Microsoft's runtime-deps base (Ubuntu 24.04) instead of ghcr.io/actions/actions-runner, which is rebuilt
# only on a runner release. The runner install follows https://github.com/actions/runner/blob/main/images/Dockerfile.
FROM mcr.microsoft.com/dotnet/runtime-deps:8.0.34-noble@sha256:7745316518f2abec3e133889558c2e8d4b616d3ca138db4c5b8c0914a0af3919 AS base

# skopeo has no release binaries and the apt one (1.13.3) cannot copy an OCI index whose entries carry an artifactType with
# --preserve-digests (kyverno, jetstack). A static build: CGO off, so no libgpgme, btrfs or devicemapper.
FROM mirror.gcr.io/library/golang:1.27-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS skopeo
# renovate: datasource=go depName=go.podman.io/skopeo
ARG SKOPEO_VERSION=v1.25.2
# hadolint ignore=DL3062 # pinned by the ARG above
RUN CGO_ENABLED=0 GOBIN=/out go install -trimpath \
  -tags "containers_image_openpgp exclude_graphdriver_btrfs exclude_graphdriver_devicemapper" \
  "go.podman.io/skopeo/cmd/skopeo@${SKOPEO_VERSION}"

# git from the Git Maintainers PPA: current upstream git instead of the 2.43 of noble, whose findings have no fix. add-apt-repository pulls
# software-properties-common and a Python stack, so it runs in this stage and only the files it wrote under /etc/apt reach the image.
FROM base AS git-ppa
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get install -y --no-install-recommends software-properties-common gpg gpg-agent ca-certificates \
  && find /etc/apt -type f | sort > /tmp/before \
  && add-apt-repository -y ppa:git-core/ppa \
  && find /etc/apt -type f | sort > /tmp/after \
  && mkdir /out \
  && comm -13 /tmp/before /tmp/after > /tmp/new \
  && cat /tmp/new \
  && tar -cf /out/ppa.tar -T /tmp/new

FROM base AS fetch
ARG TARGETOS=linux
# renovate: datasource=github-releases depName=actions/runner
ARG RUNNER_VERSION=2.338.2
# renovate: datasource=github-releases depName=actions/runner-container-hooks
ARG RUNNER_CONTAINER_HOOKS_VERSION=0.9.0
# renovate: datasource=github-releases depName=moby/moby extractVersion=^docker-v(?<version>.+)$
ARG DOCKER_VERSION=29.10.1
# renovate: datasource=github-releases depName=docker/buildx
ARG BUILDX_VERSION=0.39.1
# renovate: datasource=github-releases depName=jdx/mise
ARG MISE_VERSION=2026.12.5
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get install -y --no-install-recommends ca-certificates curl unzip \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /actions-runner
RUN curl -fsSL -o runner.tar.gz "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-${TARGETOS}-x64-${RUNNER_VERSION}.tar.gz" \
  && tar xzf runner.tar.gz && rm runner.tar.gz

# the k8s hooks of the scale sets (with and without the work volume), checked against the release's checksum files
RUN base="https://github.com/actions/runner-container-hooks/releases/download/v${RUNNER_CONTAINER_HOOKS_VERSION}" \
  && for hooks in k8s k8s-novolume; do \
    zip="actions-runner-hooks-${hooks}-${RUNNER_CONTAINER_HOOKS_VERSION}.zip" \
    && curl -fsSL -o "${zip}" "${base}/${zip}" \
    && echo "$(curl -fsSL "${base}/${zip}.sha256" | cut -d' ' -f1)  ${zip}" | sha256sum -c - \
    && unzip -q "${zip}" -d "${hooks}" && rm "${zip}"; \
  done

# only the docker client: there is no daemon in the image, `docker buildx` talks to a remote BuildKit
RUN curl -fsSL -o docker.tgz "https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_VERSION}.tgz" \
  && tar xzf docker.tgz --strip-components=1 -C /usr/local/bin docker/docker && rm docker.tgz \
  && base="https://github.com/docker/buildx/releases/download/v${BUILDX_VERSION}" \
  && curl -fsSL -o docker-buildx "${base}/buildx-v${BUILDX_VERSION}.linux-amd64" \
  && echo "$(curl -fsSL "${base}/checksums.txt" | awk -v f="*buildx-v${BUILDX_VERSION}.linux-amd64" '$2==f{print $1}')  docker-buildx" | sha256sum -c - \
  && install -D -m 0755 docker-buildx /usr/local/lib/docker/cli-plugins/docker-buildx && rm docker-buildx

# mise, checked against the release's SHASUMS256.txt
RUN base="https://github.com/jdx/mise/releases/download/v${MISE_VERSION}" \
  && curl -fsSL -o /tmp/mise "${base}/mise-v${MISE_VERSION}-linux-x64" \
  && echo "$(curl -fsSL "${base}/SHASUMS256.txt" | awk -v f="./mise-v${MISE_VERSION}-linux-x64" '$2==f{print $1}')  /tmp/mise" | sha256sum -c - \
  && install -m 0755 /tmp/mise /usr/local/bin/mise

# The runner's bundled Node trees (externals/node20, externals/node24) each ship a full npm with its own dependencies
# (tar, minimatch, brace-expansion, ...) that Trivy reports. The runner only executes the `node` binary; nothing calls
# this npm, so remove it with its launchers.
RUN rm -rf externals/node20/lib/node_modules externals/node24/lib/node_modules \
  externals/node20/bin/npm externals/node20/bin/npx externals/node20/bin/corepack \
  externals/node24/bin/npm externals/node24/bin/npx externals/node24/bin/corepack

# One stage for what every variant has: the runner, its hooks, the runner user and the wrapper of the cache server. The variants add
# their tools below; each ends with USER runner.
FROM base AS runner-root

ENV DEBIAN_FRONTEND=noninteractive \
  RUNNER_MANUALLY_TRAP_SIG=1 \
  ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT=1 \
  ImageOS=ubuntu24 \
  DOCKER_BUILDKIT=1 \
  HOME=/home/runner \
  XDG_RUNTIME_DIR=/run/user/1001 \
  MISE_YES=1 \
  PATH="/home/runner/.local/share/mise/shims:/home/runner/.local/bin:${PATH}"

# One layer, upgraded first: the base is rebuilt by Microsoft every few weeks, the OS packages in it can be older than noble-updates.
# libatomic1: Node 25+ binaries (actions/setup-node) link against it, the base does not have it (actions/runner#4591).
# git comes from the Git Maintainers PPA (stage git-ppa). Not installed: software-properties-common and build-essential (nothing here compiles).
# No man pages, docs (the copyright files stay), info or locales from any package installed below, in this and the stages built on it:
# git-man alone is the man pages of git, and nothing in a CI image reads them.
COPY --from=git-ppa /out/ppa.tar /tmp/ppa.tar
# hadolint ignore=DL3008
RUN tar -xf /tmp/ppa.tar -C / && rm /tmp/ppa.tar \
  && printf '%s\n' 'path-exclude=/usr/share/doc/*' 'path-include=/usr/share/doc/*/copyright' 'path-exclude=/usr/share/man/*' \
    'path-exclude=/usr/share/info/*' 'path-exclude=/usr/share/locale/*' > /etc/dpkg/dpkg.cfg.d/01-slim \
  && apt-get update \
  && apt-get upgrade -y \
  && apt-get install -y --no-install-recommends \
  adduser sudo lsb-release gpg-agent curl jq unzip libatomic1 ca-certificates git procps \
  && rm -rf /var/lib/apt/lists/*

RUN adduser --disabled-password --gecos "" --uid 1001 runner \
  && groupadd docker --gid 123 \
  && usermod -aG sudo runner \
  && usermod -aG docker runner \
  && echo "%sudo   ALL=(ALL:ALL) NOPASSWD:ALL" > /etc/sudoers \
  && echo "Defaults env_keep += \"DEBIAN_FRONTEND\"" >> /etc/sudoers \
  && chmod 777 /home/runner

WORKDIR /home/runner
COPY --chown=runner:docker --from=fetch /actions-runner .
COPY --from=fetch /usr/local/bin/mise /usr/local/bin/mise

# The cache-server wrapper (see the script) patches the runner binary when a scale set starts the runner through it
COPY --chmod=0755 use-cache-server /usr/local/bin/use-cache-server
RUN chown runner /home/runner/bin/Runner.Worker.dll

# The home tree, owned by the runner. .local/share/containers/storage is the podman storage mount point: without it kubelet creates the
# parents as root.
RUN mkdir -p /home/runner/.local/bin /home/runner/.local/share/containers/storage /home/runner/.cache /home/runner/.config /home/runner/.docker \
  && echo '{ "auths": {} }' > /home/runner/.docker/config.json \
  && chown -R runner:runner /home/runner/.local /home/runner/.cache /home/runner/.config /home/runner/.docker

# The repository's mise.toml (named build context "repo"): every variant preloads the tools it needs from it, and jdx/mise-action finds
# them installed. "repo" is a named build context, passed by the workflow.
# hadolint ignore=DL3022
COPY --from=repo mise.toml /etc/mise/config.toml

# ---- light: the runner and git, jq, curl; for the jobs that only filter paths, check titles and gate (arc-talos-gitops-light)
FROM runner-root AS light
USER runner
# The token (optional build secret) keeps mise's GitHub release lookups off the unauthenticated rate limit of shared runner IPs.
RUN --mount=type=secret,id=github_token,env=GITHUB_TOKEN,required=false \
    mise install gh && mise cache clear

FROM light AS smoke-light
COPY --chmod=0755 smoke-test.sh /tmp/smoke-test.sh
RUN /tmp/smoke-test.sh light

# ---- container tools: rootful podman and buildah, for the jobs that build or run containers
FROM runner-root AS container-tools
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get install -y --no-install-recommends podman uidmap fuse-overlayfs iptables buildah slirp4netns netavark \
  && rm -rf /var/lib/apt/lists/*

# Rootful storage config – no userns
RUN mkdir -p /etc/containers /var/lib/containers /run/containers/storage && \
  cat >/etc/containers/storage.conf <<'EOF'
[storage]
driver = "overlay"
runroot = "/run/containers/storage"
graphroot = "/var/lib/containers/storage"
[storage.options]
mount_program = "/usr/bin/fuse-overlayfs"
additionalimagestores = [ "/var/lib/shared",]
EOF

RUN mkdir -p /var/lib/shared && chmod -R a+rx /var/lib/shared

# 65536 IDs: rootless podman unpacks images with files owned by high IDs (65532, 10001)
# the pipe only feeds tee, a failed echo cannot go unnoticed
# hadolint ignore=DL4006
RUN echo runner:100000:65536 | tee /etc/subuid; \
  echo runner:100000:65536 | tee /etc/subgid;

COPY --from=skopeo /out/skopeo /usr/local/bin/skopeo

# ---- bootc: the bootc image builds and VM tests (arc-homeserver-bootc-build, arc-github-runner-bootc-*)
FROM container-tools AS bootc
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get install -y --no-install-recommends \
  python3 python3-yaml rsync gettext dnsutils \
  socat sqlite3 qemu-system-x86 qemu-utils \
  && rm -rf /var/lib/apt/lists/*
USER runner
# gh, crane and trivy: the jobs use them without installing. The crane archive also holds gcrane and krane, which nothing calls and
# which carry findings of their own: deleted.
RUN --mount=type=secret,id=github_token,env=GITHUB_TOKEN,required=false \
    mise install gh aqua:google/go-containerregistry aqua:aquasecurity/trivy \
  && find /home/runner/.local/share/mise/installs/aqua-google-go-containerregistry \( -name gcrane -o -name krane \) -delete \
  && mise reshim && mise cache clear

FROM bootc AS smoke-bootc
COPY --chmod=0755 smoke-test.sh /tmp/smoke-test.sh
RUN /tmp/smoke-test.sh bootc

# ---- ci: the talos-gitops jobs (arc-talos-gitops-build, -e2e): the Docker client and buildx, podman and every tool of mise.toml
FROM container-tools AS ci
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get install -y --no-install-recommends \
  file tree wget make rsync gettext dnsutils python3 python3-yaml shellcheck \
  && rm -rf /var/lib/apt/lists/*
# only the docker client: there is no daemon in the image, `docker buildx` talks to a remote BuildKit
COPY --from=fetch /usr/local/bin/docker /usr/local/bin/docker
COPY --from=fetch /usr/local/lib/docker/cli-plugins/docker-buildx /usr/local/lib/docker/cli-plugins/docker-buildx
USER runner
# uv first: the pipx backend (yamllint) needs it. gcrane and krane (same archive as crane) are unused and carry their own findings: deleted.
# The token (optional build secret) keeps mise's GitHub release lookups off the unauthenticated rate limit of shared runner IPs.
RUN --mount=type=secret,id=github_token,env=GITHUB_TOKEN,required=false \
    mise install uv && mise install \
  && find /home/runner/.local/share/mise/installs/aqua-google-go-containerregistry \( -name gcrane -o -name krane \) -delete \
  && mise reshim && mise cache clear

# The tests run during the build (workflow stage smoke-<target>) and never reach the image.
FROM ci AS smoke-ci
COPY --chmod=0755 smoke-test.sh /tmp/smoke-test.sh
RUN /tmp/smoke-test.sh ci

# the last stage is the default target
FROM ci
