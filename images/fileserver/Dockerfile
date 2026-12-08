# fileserver: one static Go binary, four modes (see README.md), whose only third-party dependency is minio-go (S3 client, pinned in go.mod/go.sum). The final image is scratch
# plus CA certificates (the rotator talks TLS to the Kubernetes API), so there is no OS to patch.
FROM mirror.gcr.io/library/golang:1.27-alpine@sha256:cf2fc05a29c7c40e7e14c6528ed5ca016d2b82daa1104c8004d9679589c7ed4d AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download && go mod verify
COPY . .
RUN CGO_ENABLED=0 go test ./... && CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/fileserver .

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
COPY --from=build /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=build /out/fileserver /fileserver
USER 65532:65532
ENTRYPOINT ["/fileserver"]
