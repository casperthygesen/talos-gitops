# Source: https://github.com/actions/runner/blob/main/images/Dockerfile
# Source: https://github.com/actions/runner/blob/main/images/Dockerfile
ARG RUNNER_VERSION=2.338.2@sha256:6d0b2d80d80f143f77dcb676e50920100bbb547e39e883454d57f45ab8c31300
FROM ghcr.io/actions/actions-runner:${RUNNER_VERSION}

# CUSTOM
USER root

# The cache-server wrapper (see the script) patches the runner binary when a scale set starts the runner through it
COPY --chmod=0755 use-cache-server /usr/local/bin/use-cache-server
RUN chown runner /home/runner/bin/Runner.Worker.dll

# The runner's bundled Node trees (externals/node20, externals/node24) each ship a full npm with its own dependencies
# (tar, minimatch, brace-expansion, ...) that Trivy reports. The runner only executes the `node` binary; nothing calls
# this npm, so remove it with its launchers.
RUN rm -rf /home/runner/externals/node20/lib/node_modules /home/runner/externals/node24/lib/node_modules \
  /home/runner/externals/node20/bin/npm /home/runner/externals/node20/bin/npx /home/runner/externals/node20/bin/corepack \
  /home/runner/externals/node24/bin/npm /home/runner/externals/node24/bin/npx /home/runner/externals/node24/bin/corepack

ENV NONINTERACTIVE=1
ENV HOMEBREW_NO_ANALYTICS=1
ENV PATH="/home/linuxbrew/.linuxbrew/bin:/home/linuxbrew/.linuxbrew/sbin:${PATH}"

RUN apt-get update \
  && apt-get install -y --no-install-recommends \
  build-essential procps curl file git tree git wget \
  podman uidmap fuse-overlayfs iptables buildah slirp4netns \
  netavark dnsutils \
  gettext rsync \
  socat sqlite3 qemu-system-x86 qemu-utils \
  python3 python3-yaml shellcheck \
  imagemagick \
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


RUN mkdir -p /var/lib/shared && \
  chmod -R a+rx /var/lib/shared

# 65536 IDs: rootless podman unpacks images with files owned by high IDs (65532, 10001)
# the pipe only feeds tee, a failed echo cannot go unnoticed
# hadolint ignore=DL4006
RUN echo runner:100000:65536 | tee /etc/subuid; \
  echo runner:100000:65536 | tee /etc/subgid;

USER runner
ENV DOCKER_BUILDKIT=1
ENV HOME=/home/runner
ENV PATH="/home/runner/.local/bin:${PATH}"
ENV XDG_RUNTIME_DIR=/run/user/1001

# Ensure the home tree exists and is owned by the runner
# .local/share/containers/storage is the podman storage mount point: without it kubelet creates the parents as root
RUN mkdir -p /home/runner/.local/bin /home/runner/.local/share/containers/storage /home/runner/.cache /home/runner/.config /home/runner/.docker

# Ensure default docker config
RUN echo "{ \"auths\": {} }" > /home/runner/.docker/config.json

# Software list: https://github.com/actions/runner-images/blob/main/images/ubuntu-slim/ubuntu-slim-Readme.md
## We use Homebrew as the primary package manager
# Install Homebrew first
RUN /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" \
  && echo >> /home/runner/.bashrc \
  && echo "eval '$(/home/linuxbrew/.linuxbrew/bin/brew shellenv)'" >> /home/runner/.bashrc

# the base image's working directory is the runner's home
# hadolint ignore=DL3045
COPY Brewfile Brewfile
RUN eval "$(/home/linuxbrew/.linuxbrew/bin/brew shellenv)" && brew bundle \
  && brew cleanup --prune=all && rm -rf "$(brew --cache)"

# A Homebrew python (a dependency of skopeo) comes first on PATH and has no PyYAML, which the CI scripts need: the apt python3 (python3-yaml) must stay the python3.
# The build fails when it does not.
# hadolint ignore=DL4006
RUN eval "$(/home/linuxbrew/.linuxbrew/bin/brew shellenv)" \
  && (brew list --formula | grep '^python@' | xargs -r brew unlink) \
  && python3 -c 'import yaml' \
  && skopeo --version

# Preload the repository's mise tools (root mise.toml, named build context "repo"): jdx/mise-action finds them installed
# "repo" is a named build context, passed by the workflow
# hadolint ignore=DL3022
COPY --from=repo mise.toml /etc/mise/config.toml
RUN eval "$(/home/linuxbrew/.linuxbrew/bin/brew shellenv)" && mise install && mise cache clear
# shims put the preloaded tools on PATH for steps that do not run mise-action
ENV PATH="/home/runner/.local/share/mise/shims:${PATH}"

ENV HOME=/home/runner

# Remove Haskell, android and dotnet
RUN rm -rf /usr/share/dotnet || true
RUN rm -rf /usr/local/lib/android || true
RUN rm -rf /opt/ghc || true
RUN rm -rf /usr/local/.ghcup || true

WORKDIR /home/runner
