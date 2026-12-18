# elevate-granter: one static Go binary with no third-party dependency, on scratch plus CA certificates (it talks TLS to the Kubernetes API).
ARG GO_IMAGE=mirror.gcr.io/library/golang:1.27-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280
FROM ${GO_IMAGE} AS build
WORKDIR /src
COPY go.mod ./
COPY *.go ./
RUN CGO_ENABLED=0 go vet ./... && CGO_ENABLED=0 go test ./... && CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/elevate-granter .

# Not part of the image: `--target govulncheck-report` writes govulncheck's findings as JSON (source mode, call traces) for the scan
# comment. VULN_DATE busts the cache of the scan step only: the vulnerability database changes daily, the source does not.
FROM build AS govulncheck
# renovate: datasource=go depName=golang.org/x/vuln
ARG GOVULNCHECK_VERSION=1.11.0
RUN CGO_ENABLED=0 GOBIN=/out go install golang.org/x/vuln/cmd/govulncheck@v${GOVULNCHECK_VERSION}
ARG VULN_DATE
RUN /out/govulncheck -format json ./... > /govulncheck.json

FROM scratch AS govulncheck-report
COPY --from=govulncheck /govulncheck.json /

FROM scratch
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /out/elevate-granter /elevate-granter
USER 65532:65532
ENTRYPOINT ["/elevate-granter"]
