# The mirror signer (k8s/infra/registry-system/mirror-signer): python3 with PyYAML, cosign and skopeo, nothing else. Distroless: no shell,
# no package manager, so a scan finds only the Python runtime and its libraries. The code (signer.py) comes from a ConfigMap.

# skopeo has no release binaries: a static build (CGO off, so no libgpgme, btrfs or devicemapper).
FROM mirror.gcr.io/library/golang:1.27-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS skopeo
# renovate: datasource=go depName=go.podman.io/skopeo
ARG SKOPEO_VERSION=v1.25.2
# hadolint ignore=DL3062 # pinned by the ARG above
RUN CGO_ENABLED=0 GOBIN=/out go install -trimpath \
  -tags "containers_image_openpgp exclude_graphdriver_btrfs exclude_graphdriver_devicemapper" \
  "go.podman.io/skopeo/cmd/skopeo@${SKOPEO_VERSION}"

FROM mirror.gcr.io/library/python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS fetch
# the tool version of the image tag
# renovate: datasource=github-releases depName=sigstore/cosign
ARG COSIGN_VERSION=3.1.6
# renovate: datasource=pypi depName=PyYAML
ARG PYYAML_VERSION=6.0.3
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl && rm -rf /var/lib/apt/lists/*
# cosign, checked against the release's checksum file
RUN base="https://github.com/sigstore/cosign/releases/download/v${COSIGN_VERSION}" \
  && curl -fsSL -o /tmp/cosign "${base}/cosign-linux-amd64" \
  && echo "$(curl -fsSL "${base}/cosign_checksums.txt" | awk '$2=="cosign-linux-amd64"{print $1}')  /tmp/cosign" | sha256sum -c - \
  && install -m 0755 /tmp/cosign /usr/local/bin/cosign
# PyYAML for the same Python minor as the distroless base (3.13)
RUN pip install --no-cache-dir --only-binary :all: --target /deps "pyyaml==${PYYAML_VERSION}"
# skopeo refuses to run without a signature policy
RUN mkdir -p /etc/containers && echo '{"default":[{"type":"insecureAcceptAnything"}]}' > /etc/containers/policy.json

FROM gcr.io/distroless/python3-debian13:debug-nonroot@sha256:9981395a3fd38275a45b205f84717c2d8bccc67af084d29bf16e114b9a2cef4c AS smoke
COPY --from=fetch /usr/local/bin/cosign /usr/local/bin/cosign
COPY --from=skopeo /out/skopeo /usr/local/bin/skopeo
COPY --from=fetch /deps /deps
COPY --from=fetch /etc/containers/policy.json /etc/containers/policy.json
ENV PYTHONPATH=/deps
# the stage is the debug variant (a busybox shell), so the tests run in it; the image below has none
COPY smoke_test.py /tmp/smoke_test.py
# signer.py is checked for syntax against this Python (named build context "repo")
# hadolint ignore=DL3022
COPY --from=repo k8s/infra/registry-system/mirror-signer/signer.py /tmp/signer.py
RUN ["python3", "/tmp/smoke_test.py"]

FROM gcr.io/distroless/python3-debian13:nonroot@sha256:a776eb5b6be753e3b29c1c45ddb7c4f1c1f813c35089f9598686d2b3b2e984ec
COPY --from=fetch /usr/local/bin/cosign /usr/local/bin/cosign
COPY --from=skopeo /out/skopeo /usr/local/bin/skopeo
COPY --from=fetch /deps /deps
COPY --from=fetch /etc/containers/policy.json /etc/containers/policy.json
ENV PYTHONPATH=/deps
# the entrypoint of the base is python3; the CronJob sets the command
