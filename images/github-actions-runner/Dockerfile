# The runner images (targets light, bootc and ci), built on Microsoft's runtime-deps base (Ubuntu 24.04) instead of
# ghcr.io/actions/actions-runner, which is rebuilt only on a runner release. The runner install follows
# https://github.com/actions/runner/blob/main/images/Dockerfile.
FROM mcr.microsoft.com/dotnet/runtime-deps:10.0.16-noble@sha256:b1a0b1e8116082810ca5962a25a5fbbbc5c1254562305454f6747122dbf25545 AS base

# ---- skopeo: no release binaries, and the apt one (1.13.3) cannot copy an OCI index whose entries carry an artifactType with
# --preserve-digests (kyverno, jetstack). A static build: CGO off, so no libgpgme, btrfs or devicemapper.
FROM mirror.gcr.io/library/golang:1.27-alpine@sha256:d2a2953d97dbb8118f3cb2bb1e6984f85449b4439aca1be3a0882f2df21af8c3 AS skopeo
# renovate: datasource=go depName=go.podman.io/skopeo
ARG SKOPEO_VERSION=1.25.2
# hadolint ignore=DL3062 # pinned by the ARG above
RUN CGO_ENABLED=0 GOBIN=/out go install -trimpath \
  -tags "containers_image_openpgp exclude_graphdriver_btrfs exclude_graphdriver_devicemapper" \
  "go.podman.io/skopeo/cmd/skopeo@v${SKOPEO_VERSION}"

# ---- fetch: the runner, its hooks, the Docker client and mise, each checked against a checksum where the release has one
FROM base AS fetch
ARG TARGETOS=linux
# renovate: datasource=github-releases depName=actions/runner
ARG RUNNER_VERSION=2.339.0
# renovate: datasource=github-releases depName=actions/runner-container-hooks
ARG RUNNER_CONTAINER_HOOKS_VERSION=0.9.0
# renovate: datasource=github-releases depName=moby/moby extractVersion=^docker-v(?<version>.+)$
ARG DOCKER_VERSION=29.10.2
# renovate: datasource=github-releases depName=docker/buildx
ARG BUILDX_VERSION=0.39.1
# renovate: datasource=github-releases depName=jdx/mise
ARG MISE_VERSION=2026.12.10
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get install -y --no-install-recommends ca-certificates curl unzip \
  && rm -rf /var/lib/apt/lists/*

WORKDIR /actions-runner
RUN curl -fsSL -o runner.tar.gz "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-${TARGETOS}-x64-${RUNNER_VERSION}.tar.gz" \
  && tar xzf runner.tar.gz && rm runner.tar.gz

# the k8s hooks of the scale sets, with and without the work volume
RUN base="https://github.com/actions/runner-container-hooks/releases/download/v${RUNNER_CONTAINER_HOOKS_VERSION}" \
  && for hooks in k8s k8s-novolume; do \
    zip="actions-runner-hooks-${hooks}-${RUNNER_CONTAINER_HOOKS_VERSION}.zip" \
    && curl -fsSL -o "${zip}" "${base}/${zip}" \
    && echo "$(curl -fsSL "${base}/${zip}.sha256" | cut -d' ' -f1)  ${zip}" | sha256sum -c - \
    && unzip -q "${zip}" -d "${hooks}" && rm "${zip}"; \
  done

# the runner's bundled Node trees each ship a full npm whose dependencies Trivy reports; the runner only executes `node`
RUN rm -rf externals/node2?/lib/node_modules externals/node2?/bin/npm externals/node2?/bin/npx externals/node2?/bin/corepack

# the Docker client goes into /usr/local/bin; the daemon binaries of the same tarball wait in /docker-daemon for the docker target
RUN curl -fsSL -o docker.tgz "https://download.docker.com/linux/static/stable/x86_64/docker-${DOCKER_VERSION}.tgz" \
  && tar xzf docker.tgz --strip-components=1 -C /usr/local/bin docker/docker \
  && mkdir /docker-daemon && tar xzf docker.tgz --strip-components=1 -C /docker-daemon --exclude=docker/docker && rm docker.tgz \
  && base="https://github.com/docker/buildx/releases/download/v${BUILDX_VERSION}" \
  && curl -fsSL -o docker-buildx "${base}/buildx-v${BUILDX_VERSION}.linux-amd64" \
  && echo "$(curl -fsSL "${base}/checksums.txt" | awk -v f="*buildx-v${BUILDX_VERSION}.linux-amd64" '$2==f{print $1}')  docker-buildx" | sha256sum -c - \
  && install -D -m 0755 docker-buildx /usr/local/lib/docker/cli-plugins/docker-buildx && rm docker-buildx

RUN base="https://github.com/jdx/mise/releases/download/v${MISE_VERSION}" \
  && curl -fsSL -o /tmp/mise "${base}/mise-v${MISE_VERSION}-linux-x64" \
  && echo "$(curl -fsSL "${base}/SHASUMS256.txt" | awk -v f="./mise-v${MISE_VERSION}-linux-x64" '$2==f{print $1}')  /tmp/mise" | sha256sum -c - \
  && install -m 0755 /tmp/mise /usr/local/bin/mise

# ---- runner-root: what every variant has (the runner, git, the runner user, mise); the variants below add their tools and end with USER runner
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

# No man pages, docs (the copyright files stay), info or locales from any package installed from here on, in the stages below too.
RUN printf '%s\n' 'path-exclude=/usr/share/doc/*' 'path-include=/usr/share/doc/*/copyright' 'path-exclude=/usr/share/man/*' \
  'path-exclude=/usr/share/info/*' 'path-exclude=/usr/share/locale/*' > /etc/dpkg/dpkg.cfg.d/01-slim

# One layer:
# - upgrade first: the base is rebuilt by Microsoft every few weeks, so its packages can be older than noble-updates
# - git from the Git Maintainers PPA, as upstream does: current git instead of the 2.43 of noble, whose findings have no fix.
#   add-apt-repository needs software-properties-common (and a Python stack), which is purged again before the layer ends
# - libatomic1: Node 25+ binaries (actions/setup-node) link against it (actions/runner#4591)
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get upgrade -y \
  && apt-get install -y --no-install-recommends software-properties-common gpg gpg-agent ca-certificates \
  && add-apt-repository -y ppa:git-core/ppa \
  && apt-get install -y --no-install-recommends adduser sudo lsb-release curl jq unzip xz-utils openssh-client libatomic1 procps git \
  && apt-get purge -y --auto-remove software-properties-common \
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
# the repository's mise.toml (named build context "repo"); each variant preloads the tools it needs, jdx/mise-action finds them installed
# hadolint ignore=DL3022
COPY --from=repo mise.toml /etc/mise/config.toml

# A scale set that starts the runner through this wrapper gets the in-cluster cache server (the script patches Runner.Worker.dll)
COPY --chmod=0755 use-cache-server /usr/local/bin/use-cache-server
RUN chown runner /home/runner/bin/Runner.Worker.dll

# The home tree, owned by the runner. .local/share/containers/storage is the podman mount point: without it kubelet creates the parents as root.
RUN mkdir -p .local/bin .local/share/containers/storage .cache .config .docker \
  && echo '{ "auths": {} }' > .docker/config.json \
  && chown -R runner:runner .local .cache .config .docker

# ---- light: for the jobs that only filter paths, check titles and gate (arc-talos-gitops-light)
FROM runner-root AS light
USER runner
# the optional build secret keeps mise's GitHub release lookups off the rate limit of shared runner IPs
RUN --mount=type=secret,id=github_token,env=GITHUB_TOKEN,required=false \
    mise install gh && mise cache clear

FROM light AS smoke-light
COPY --chmod=0755 smoke-test.sh /tmp/smoke-test.sh
RUN /tmp/smoke-test.sh light

# ---- container-tools: rootful podman and buildah, for the jobs that build or run containers
FROM runner-root AS container-tools
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get install -y --no-install-recommends podman uidmap fuse-overlayfs iptables buildah slirp4netns netavark \
  && rm -rf /var/lib/apt/lists/*
COPY storage.conf /etc/containers/storage.conf
# 65536 IDs: rootless podman unpacks images with files owned by high IDs (65532, 10001)
RUN mkdir -p /var/lib/containers /run/containers/storage /var/lib/shared \
  && chmod a+rx /var/lib/shared \
  && echo runner:100000:65536 > /etc/subuid \
  && cp /etc/subuid /etc/subgid
COPY --from=skopeo /out/skopeo /usr/local/bin/skopeo

# ---- bootc: the bootc image builds and VM tests (arc-homeserver-bootc-build, arc-github-runner-bootc-*)
FROM container-tools AS bootc
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get install -y --no-install-recommends python3 python3-yaml rsync gettext dnsutils socat sqlite3 qemu-system-x86 qemu-utils \
  && rm -rf /var/lib/apt/lists/*
USER runner
# gh, crane and trivy: the jobs use them without installing. gcrane and krane come in the crane archive, nothing calls them and
# they carry findings of their own.
RUN --mount=type=secret,id=github_token,env=GITHUB_TOKEN,required=false \
    mise install gh aqua:google/go-containerregistry aqua:aquasecurity/trivy \
  && find ~/.local/share/mise/installs/aqua-google-go-containerregistry \( -name gcrane -o -name krane \) -delete \
  && mise reshim && mise cache clear

FROM bootc AS smoke-bootc
COPY --chmod=0755 smoke-test.sh /tmp/smoke-test.sh
RUN /tmp/smoke-test.sh bootc

# ---- ci: the talos-gitops jobs (arc-talos-gitops-build, -e2e): the Docker client and buildx, podman and every tool of mise.toml
FROM container-tools AS ci
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get install -y --no-install-recommends file tree wget make rsync gettext dnsutils python3 python3-yaml shellcheck \
  && rm -rf /var/lib/apt/lists/*
COPY --from=fetch /usr/local/bin/docker /usr/local/bin/docker
COPY --from=fetch /usr/local/lib/docker/cli-plugins/docker-buildx /usr/local/lib/docker/cli-plugins/docker-buildx
USER runner
# uv first: the pipx backend (yamllint) needs it
RUN --mount=type=secret,id=github_token,env=GITHUB_TOKEN,required=false \
    mise install uv && mise install \
  && find ~/.local/share/mise/installs/aqua-google-go-containerregistry \( -name gcrane -o -name krane \) -delete \
  && mise reshim && mise cache clear

FROM ci AS smoke-ci
COPY --chmod=0755 smoke-test.sh /tmp/smoke-test.sh
RUN /tmp/smoke-test.sh ci

# ---- docker: ci plus the Docker daemon (dockerd, containerd, runc), for the runner VMs of github-runner-bootc, whose entrypoint
# starts dockerd in the runner container. The ARC scale sets keep ci: they run a DinD sidecar.
FROM ci AS docker
USER root
COPY --from=fetch /docker-daemon/ /usr/local/bin/
USER runner

FROM docker AS smoke-docker
COPY --chmod=0755 smoke-test.sh /tmp/smoke-test.sh
RUN /tmp/smoke-test.sh docker

# the last stage is the default target
FROM ci
