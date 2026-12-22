# Claude Code self-hosted environment runner (https://code.claude.com/docs/en/self-hosted-environments-deploy).
# Anthropic publishes no runner image, so this wraps the claude binary. Runs as non-root.
# govulncheck is built from source: it has no release binaries. Same pinned Go image as images/fileserver.
FROM mirror.gcr.io/library/golang:1.27-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS govulncheck
# renovate: datasource=go depName=golang.org/x/vuln
ARG GOVULNCHECK_VERSION=v1.10.0
RUN CGO_ENABLED=0 GOBIN=/out go install -trimpath "golang.org/x/vuln/cmd/govulncheck@${GOVULNCHECK_VERSION}"

# resvg builds static on musl; the crate has no C dependencies, so no extra packages are needed.
FROM mirror.gcr.io/library/rust:1.100.1-alpine@sha256:18f976945a72e7862f00f6aa3b3c96e4abb0db4316dbb098498b0eb1b936c915 AS resvg
# renovate: datasource=crate depName=resvg
ARG RESVG_VERSION=0.51.0
RUN cargo install resvg --version "${RESVG_VERSION}" --locked --root /out

# Build stage: mise installs the CLI tools pinned in images/claude-runner/mise.toml; only their binaries reach the final image,
# which therefore carries no mise. mise verifies each download against the checksums its registry lists. Its download cache is
# a BuildKit cache mount, which the build workflow keeps in the GitHub runner cache (buildkit-cache-dance, hosted runners).
FROM mirror.gcr.io/library/alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc AS mise
# renovate: datasource=github-releases depName=jdx/mise
ARG MISE_VERSION=2026.12.6
RUN apk add --no-cache bash curl ca-certificates font-dejavu
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# mise itself, checksum verified against the release's SHASUMS256.txt
RUN base="https://github.com/jdx/mise/releases/download/v${MISE_VERSION}" \
 && cd /tmp \
 && curl -fsSL "${base}/mise-v${MISE_VERSION}-linux-x64-musl" -o mise \
 && echo "$(curl -fsSL "${base}/SHASUMS256.txt" | awk -v f="./mise-v${MISE_VERSION}-linux-x64-musl" '$2==f{print $1}')  mise" | sha256sum -c - \
 && install -m 0755 mise /usr/local/bin/mise
COPY mise.toml /etc/mise/config.toml
ENV MISE_DATA_DIR=/opt/mise MISE_CACHE_DIR=/mise-cache MISE_YES=1
# The token (optional build secret) keeps mise's GitHub release lookups off the unauthenticated rate limit of shared runner IPs.
RUN --mount=type=cache,target=/mise-cache \
    --mount=type=secret,id=github_token,env=GITHUB_TOKEN,required=false \
    mise install \
 && mkdir /out \
 && for tool in kubectl gh crane yq kustomize kubeconform flux-schema helm actionlint talosctl; do \
      install -m 0755 "$(mise which "$tool")" "/out/$tool"; \
    done \
 && mkdir /fonts && cp /usr/share/fonts/dejavu/DejaVuSans.ttf /usr/share/fonts/dejavu/DejaVuSans-Bold.ttf /fonts/

FROM mirror.gcr.io/library/alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc

# Renovate bumps the version. The linux-x64-musl checksum is read from the release manifest at build time
# (https://downloads.claude.ai/claude-code-releases/<version>/manifest.json), so there is nothing to bump by hand.
# renovate: datasource=npm depName=@anthropic-ai/claude-code
ARG CLAUDE_CODE_VERSION=2.1.353
# renovate: datasource=github-releases depName=controlplaneio-fluxcd/flux-operator
ARG FLUX_OPERATOR_VERSION=0.64.1
# renovate: datasource=github-releases depName=grafana/mcp-grafana
ARG MCP_GRAFANA_VERSION=2.10.0
# renovate: datasource=pypi depName=yamllint
ARG YAMLLINT_VERSION=1.38.0

# The GNU userland keeps the scripts and skills working as on Debian (BusyBox differs in flags); libgcc, libstdc++ and
# ripgrep are what the musl build of claude needs (USE_BUILTIN_RIPGREP below).
RUN apk add --no-cache \
      bash git curl ca-certificates openssh-client-default jq python3 py3-pip shellcheck make \
      coreutils findutils grep sed gawk diffutils libgcc libstdc++ ripgrep
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN base="https://downloads.claude.ai/claude-code-releases/${CLAUDE_CODE_VERSION}" \
 && sha="$(curl -fsSL "${base}/manifest.json" | jq -er '.platforms."linux-x64-musl".checksum')" \
 && curl -fsSL "${base}/linux-x64-musl/claude" -o /usr/local/bin/claude \
 && echo "${sha}  /usr/local/bin/claude" | sha256sum -c - \
 && chmod +x /usr/local/bin/claude

# kubectl, gh, crane, yq, kustomize, kubeconform, flux-schema, helm, actionlint and talosctl come from the mise stage
# (versions in images/claude-runner/mise.toml). kubectl stays within one minor version of the cluster.
# crane is for read-only inspection of image manifests, configs and layer sizes; signatures are read from zot's verdict
# (the image-inspect skill), so the image carries no cosign; yq is the mikefarah one the repo's CI scripts
# use; kustomize, kubeconform, flux-schema, helm and actionlint are behind scripts/validate.sh and the lint job of
# .github/workflows/validate.yaml; talosctl reaches the Talos API through Omni with a read-only service account
# (OMNI_SERVICE_ACCOUNT_KEY and the talosconfig ConfigMap, see k8s/apps/claude-system/README.md).
COPY --from=mise /out/kubectl /out/crane /out/yq /out/kustomize /out/kubeconform /out/flux-schema /out/helm /out/actionlint /out/talosctl /usr/local/bin/
# The real gh lives outside PATH; the gh wrapper hands it the mounted token (see below), so tokens refreshed by the CronJob
# are picked up.
COPY --from=mise /out/gh /usr/local/libexec/gh
# resvg (SVG to PNG): one static binary built from source (no release binary for musl). It reads the two DejaVu fonts copied
# here, with no fontconfig or cairo stack.
COPY --from=resvg /out/bin/resvg /usr/local/bin/resvg
COPY --from=mise /fonts/ /usr/share/fonts/dejavu/
COPY gh-wrapper /usr/local/bin/gh
RUN chmod +x /usr/local/bin/gh

# govulncheck (scripts: govulncheck-image): reads a Go binary pulled out of a cluster image and lists the vulnerable symbols in it
COPY --from=govulncheck /out/govulncheck /usr/local/bin/govulncheck
COPY govulncheck-image /usr/local/bin/govulncheck-image
# image-files: lists the files of a cluster image and prints one text file (nothing written to disk)
COPY image-files /usr/local/bin/image-files

# Flux MCP server (https://fluxcd.control-plane.io/mcp/), checksum verified against the release's checksums file.
# The deployment registers it read-only; it talks to the cluster with the pod's ServiceAccount.
RUN base="https://github.com/controlplaneio-fluxcd/flux-operator/releases/download/v${FLUX_OPERATOR_VERSION}" \
 && tarball="flux-operator-mcp_${FLUX_OPERATOR_VERSION}_linux_amd64.tar.gz" \
 && cd /tmp \
 && curl -fsSL "${base}/${tarball}" -o "${tarball}" \
 && curl -fsSL "${base}/flux-operator_${FLUX_OPERATOR_VERSION}_checksums.txt" | grep -F "  ${tarball}" | sha256sum -c - \
 && tar -xzf "${tarball}" flux-operator-mcp \
 && install -m 0755 flux-operator-mcp /usr/local/bin/flux-operator-mcp \
 && rm -rf "${tarball}" flux-operator-mcp

# Grafana MCP server (https://github.com/grafana/mcp-grafana), a static Go binary, checksum verified against the release's checksums file
# (anchored with $: the file also lists a .sbom.json next to each tarball). The deployment registers it with --disable-write.
RUN base="https://github.com/grafana/mcp-grafana/releases/download/v${MCP_GRAFANA_VERSION}" \
 && tarball="mcp-grafana_Linux_x86_64.tar.gz" \
 && cd /tmp \
 && curl -fsSL "${base}/${tarball}" -o "${tarball}" \
 && curl -fsSL "${base}/mcp-grafana_${MCP_GRAFANA_VERSION}_checksums.txt" | grep -E "  mcp-grafana_Linux_x86_64\.tar\.gz\$" | sha256sum -c - \
 && tar -xzf "${tarball}" mcp-grafana \
 && install -m 0755 mcp-grafana /usr/local/bin/mcp-grafana \
 && rm -rf "${tarball}" mcp-grafana

# yamllint at the version CI pins; Alpine's pip is externally managed, hence --break-system-packages. pip, the GUI/demo
# parts of the stdlib and bytecode caches are not needed at runtime, so they go in the same layer.
RUN pip install --no-cache-dir --break-system-packages "yamllint==${YAMLLINT_VERSION}" \
 && apk del --no-cache py3-pip \
 && rm -rf /usr/lib/python3.14/site-packages/pip* /usr/lib/python3.14/ensurepip /usr/lib/python3.14/tkinter \
      /usr/lib/python3.14/turtledemo /usr/lib/python3.14/idlelib /usr/lib/python3.14/pydoc_data \
 && find /usr/lib/python3.14 -name __pycache__ -type d -prune -exec rm -rf {} + \
 && yamllint --version

# GitHub access: a token mounted at /etc/github/token, handed to git only for github.com
COPY git-credential-github-token /usr/local/bin/git-credential-github-token
RUN chmod +x /usr/local/bin/git-credential-github-token \
 && git config --system credential.helper /usr/local/bin/git-credential-github-token \
 && git config --system user.name "Claude" \
 && git config --system user.email "noreply@anthropic.com" \
 && git config --system --add safe.directory '*'

RUN addgroup -g 65532 claude \
 && adduser -D -u 65532 -G claude -h /home/claude -s /bin/bash claude \
 && mkdir -p /workspace && chown claude:claude /workspace
USER 65532
ENV HOME=/home/claude USE_BUILTIN_RIPGREP=0
WORKDIR /workspace
ENTRYPOINT ["claude"]
