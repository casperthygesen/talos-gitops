# One static Go binary on scratch. The exporter reads Mosquitto's $SYS topics and the Shelly status topics over mutual TLS
# (no OS, no CA bundle: the broker CA comes from MQTT_CA).
ARG GO_IMAGE=mirror.gcr.io/library/golang:1.27-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280
FROM ${GO_IMAGE} AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY main.go .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/mosquitto-exporter .

FROM scratch
COPY --from=build /out/mosquitto-exporter /mosquitto-exporter
USER 65532:65532
EXPOSE 9234
ENTRYPOINT ["/mosquitto-exporter"]
