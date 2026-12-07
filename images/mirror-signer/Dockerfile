# The mirror signer (signer.py): signs the mirror copies in zot that .github/mirror/ lists. cosign and crane are copied from their
# images; upstream_verify.py is the script the mirror workflows use, passed in as the build context `ci` (scripts/ci).
FROM ghcr.io/sigstore/cosign/cosign:v3.1.6@sha256:7d08ec40d6f6fd9ced81a498c367ee6d4dd90d73218f58a791f78661bdbef769 AS cosign
FROM gcr.io/go-containerregistry/crane:v0.22.1@sha256:1f968817b95790bed063f71175aa6b8ff879fa17064020415f3e18bb6e6a36e1 AS crane

FROM mirror.gcr.io/library/python:3.15-alpine@sha256:0f9552bb28711333da16915ec146f5e6bb44a7fdac9ced15dc17c2e0206346dd
# renovate: datasource=pypi depName=PyYAML
ARG PYYAML_VERSION=6.0.4
RUN pip install --no-cache-dir "pyyaml==${PYYAML_VERSION}"
COPY --from=cosign /ko-app/cosign /usr/local/bin/cosign
COPY --from=crane /ko-app/crane /usr/local/bin/crane
WORKDIR /app
COPY --from=ci upstream_verify.py .
COPY signer.py test_signer.py ./
RUN python3 -m unittest -q && rm test_signer.py
USER 65532:65532
ENTRYPOINT ["python3", "/app/signer.py"]
