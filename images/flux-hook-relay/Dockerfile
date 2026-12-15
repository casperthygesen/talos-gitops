# One static Go binary on scratch (standard library only: no OS, no CA bundle, no shell). The relay talks plain HTTP to the Receiver in the cluster.
ARG GO_IMAGE=mirror.gcr.io/library/golang:1.27-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280
FROM ${GO_IMAGE} AS build
WORKDIR /src
COPY go.mod ./
COPY main.go .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/flux-hook-relay .

# Not part of the image: `--target govulncheck-report` writes govulncheck's findings as JSON (source mode, call traces) for the scan
# comment. VULN_DATE busts the cache of the scan step only: the vulnerability database changes daily, the source does not.
FROM build AS govulncheck
# renovate: datasource=go depName=golang.org/x/vuln
ARG GOVULNCHECK_VERSION=1.10.0
RUN CGO_ENABLED=0 GOBIN=/out go install golang.org/x/vuln/cmd/govulncheck@v${GOVULNCHECK_VERSION}
ARG VULN_DATE
RUN /out/govulncheck -format json ./... > /govulncheck.json

FROM scratch AS govulncheck-report
COPY --from=govulncheck /govulncheck.json /

FROM scratch
COPY --from=build /out/flux-hook-relay /flux-hook-relay
USER 65532:65532
EXPOSE 8080 8081
ENTRYPOINT ["/flux-hook-relay"]
