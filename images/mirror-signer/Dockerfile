# The mirror signer (k8s/infra/mirror-signer-system/mirror-signer): python3 with PyYAML, cosign and skopeo, nothing else. Canonical's chiselled
# Python rock (Ubuntu 24.04, Python 3.12): no shell, no package manager, only the packages Python needs. The code (signer.py) comes from
# a ConfigMap, the CronJob sets the command.

# skopeo has no release binaries: a static build (CGO off, so no libgpgme, btrfs or devicemapper).
FROM mirror.gcr.io/library/golang:1.27-alpine@sha256:d2a2953d97dbb8118f3cb2bb1e6984f85449b4439aca1be3a0882f2df21af8c3 AS skopeo
# renovate: datasource=go depName=go.podman.io/skopeo
ARG SKOPEO_VERSION=1.25.2
# hadolint ignore=DL3062 # pinned by the ARG above
RUN CGO_ENABLED=0 GOBIN=/out go install -trimpath \
  -tags "containers_image_openpgp exclude_graphdriver_btrfs exclude_graphdriver_devicemapper" \
  "go.podman.io/skopeo/cmd/skopeo@v${SKOPEO_VERSION}"

FROM mirror.gcr.io/ubuntu/python:3.12-24.04@sha256:a5d62cd654c7e51cccba6796022406e9fd81e1290ac18a773d9f0f97e8e0df1e AS base

FROM mirror.gcr.io/library/python:3.15-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS fetch
# the tool version of the image tag
# renovate: datasource=github-releases depName=sigstore/cosign
ARG COSIGN_VERSION=3.1.6
# renovate: datasource=pypi depName=PyYAML
ARG PYYAML_VERSION=6.0.4
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl && rm -rf /var/lib/apt/lists/*
# cosign, checked against the release's checksum file
RUN base="https://github.com/sigstore/cosign/releases/download/v${COSIGN_VERSION}" \
  && curl -fsSL -o /tmp/cosign "${base}/cosign-linux-amd64" \
  && echo "$(curl -fsSL "${base}/cosign_checksums.txt" | awk '$2=="cosign-linux-amd64"{print $1}')  /tmp/cosign" | sha256sum -c - \
  && install -m 0755 /tmp/cosign /usr/local/bin/cosign
# PyYAML for the Python of the base image (3.12, cp312): this stage's pip is newer, so the target is named. The smoke test imports it.
RUN pip install --no-cache-dir --only-binary :all: --target /deps \
  --implementation cp --python-version 3.12 --abi cp312 --platform manylinux2014_x86_64 "pyyaml==${PYYAML_VERSION}"
# skopeo refuses to run without a signature policy
RUN mkdir -p /etc/containers && echo '{"default":[{"type":"insecureAcceptAnything"}]}' > /etc/containers/policy.json

FROM base AS smoke
COPY --from=fetch /usr/local/bin/cosign /usr/local/bin/cosign
COPY --from=skopeo /out/skopeo /usr/local/bin/skopeo
COPY --from=fetch /deps /deps
COPY --from=fetch /etc/containers/policy.json /etc/containers/policy.json
ENV PYTHONPATH=/deps
# no shell in this image either: the tests are one Python script, run in exec form
COPY smoke_test.py /tmp/smoke_test.py
# signer.py is checked for syntax against this Python (named build context "repo")
# hadolint ignore=DL3022
COPY --from=repo k8s/infra/mirror-signer-system/mirror-signer/signer.py /tmp/signer.py
RUN ["python3", "/tmp/smoke_test.py"]

FROM base
COPY --from=fetch /usr/local/bin/cosign /usr/local/bin/cosign
COPY --from=skopeo /out/skopeo /usr/local/bin/skopeo
COPY --from=fetch /deps /deps
COPY --from=fetch /etc/containers/policy.json /etc/containers/policy.json
ENV PYTHONPATH=/deps
# the rock's entrypoint is pebble; the CronJob sets the command, python3 stays the default
ENTRYPOINT ["/usr/bin/python3"]
