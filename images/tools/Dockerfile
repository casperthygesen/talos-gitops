# Build stage: mise installs kubectl and yq at the versions pinned in images/tools/mise.toml, so a bump of any other CI
# tool in the root mise.toml does not touch this image. Only the two binaries reach the final image, which therefore
# carries no mise.
FROM mirror.gcr.io/library/alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc AS mise
# renovate: datasource=github-releases depName=jdx/mise
ARG MISE_VERSION=2026.12.11
RUN apk add --no-cache bash curl ca-certificates
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# mise itself, checksum verified against the release's SHASUMS256.txt
RUN base="https://github.com/jdx/mise/releases/download/v${MISE_VERSION}" \
 && cd /tmp \
 && curl -fsSL "${base}/mise-v${MISE_VERSION}-linux-x64-musl" -o mise \
 && echo "$(curl -fsSL "${base}/SHASUMS256.txt" | awk -v f="./mise-v${MISE_VERSION}-linux-x64-musl" '$2==f{print $1}')  mise" | sha256sum -c - \
 && install -m 0755 mise /usr/local/bin/mise
COPY mise.toml /etc/mise/config.toml
ENV MISE_DATA_DIR=/opt/mise
RUN mise install kubectl yq \
 && install -m 0755 "$(mise which kubectl)" /out-kubectl \
 && install -m 0755 "$(mise which yq)" /out-yq

# Tools for in-cluster Jobs and init containers: curl, jq, yq, kubectl, bash, git, zip. Runs as non-root.
# Same package set as https://gitlab.com/gitlab-ci-utils/curl-jq, plus yq and kubectl, on the Alpine base of claude-runner.
FROM mirror.gcr.io/library/alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc

# coreutils for `date -d` and friends, as in curl-jq
RUN apk add --no-cache bash git curl jq ca-certificates coreutils zip
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Version of this image, the leading part of its tag. Bump it by hand on a breaking change; it must stay above the earlier
# 1.37.2 tags, or Renovate reads a new build as a downgrade.
ARG TOOLS_VERSION=2.0.0

# kubectl and yq versions come from images/tools/mise.toml; keep kubectl within one minor version of the cluster. The image tag is <TOOLS_VERSION>-YYYYMMDD.run.
COPY --from=mise /out-kubectl /usr/local/bin/kubectl
COPY --from=mise /out-yq /usr/local/bin/yq

USER 65532
