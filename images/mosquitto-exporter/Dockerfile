# One static Go binary on scratch. The exporter reads Mosquitto's $SYS topics and the Shelly status topics over mutual TLS
# (no OS, no CA bundle: the broker CA comes from MQTT_CA).
ARG GO_IMAGE=mirror.gcr.io/library/golang:1.27-alpine@sha256:cf2fc05a29c7c40e7e14c6528ed5ca016d2b82daa1104c8004d9679589c7ed4d
FROM ${GO_IMAGE} AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY main.go .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/mosquitto-exporter .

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
COPY --from=build /out/mosquitto-exporter /mosquitto-exporter
USER 65532:65532
EXPOSE 9234
ENTRYPOINT ["/mosquitto-exporter"]
