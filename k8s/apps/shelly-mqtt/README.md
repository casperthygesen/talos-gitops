# shelly-mqtt

Shelly H&T Gen3 (USB powered, wakes every 5 minutes) and Outdoor PlugS Gen3 (mains powered) -> Mosquitto (mTLS, `192.168.1.241:8883`) -> mosquitto-exporter sidecar -> Prometheus.
The H&T sleeps with Wi-Fi off between wakes, so it cannot be scraped; the devices push.

- Network: the Shelly is on the UniFi `IoT` network (VLAN 30, 192.168.7.0/24, Isolate Network on). A policy `IoT to MQTT broker`
  allows TCP 8883 to 192.168.1.241 only. The Cilium policy admits the same CIDR.
- Auth: client certificate, CN = MQTT username (`shelly-ht`, `mosquitto-exporter`); topics are limited in `acl`.
- Metrics: the `exporter` sidecar in the Mosquitto pod (`images/mosquitto-exporter`) reads `$SYS/#` and the JSON topics listed in `readings.json` over `127.0.0.1` with the `mqtt-client-mosquitto-exporter` certificate and serves `:9234` (PodMonitor `mosquitto`).
- Topics: one prefix per device, `shelly/ht-1` (H&T), `shelly/pill-1` (Pill) and `shelly/plug-1` (Outdoor PlugS), status on `<prefix>/status/<component>:<id>`. All share the `shelly-ht` client certificate; the ACL limits it to those prefixes. The plug's `switch:0` status gives `shelly_power_watts`, `shelly_voltage_volts`, `shelly_current_amperes`, `shelly_energy_watt_hours_total` and `shelly_output_on`.

## Device setup (manual, once)

1. Export `tls.crt` of Secret `shelly-mqtt-ca` (the CA certificate; its key stays in the cluster) and `tls.crt` and `tls.key` of Secret `mqtt-client-shelly-ht`. Keep the key out of chats, PRs and the repo. Do not use the `ca.crt` inside `mqtt-client-shelly-ht`: it is the CA certificate at the time the client certificate was issued and can be older.
2. Upload them to the Shelly while it is awake (reset button, or setup mode). Method names: see Shelly's "SSL support for outbound connections".
3. `Mqtt.SetConfig`: `enable: true`, `server: "192.168.1.241:8883"`, `ssl_ca: "user_ca.pem"`, `use_client_cert: true`,
   `status_ntf: true`, `topic_prefix: "shelly/ht-1"`.

The client certificate lasts 2 years and the device cannot renew it: repeat the upload before it expires.

## Adding metrics

`readings.json` (ConfigMap `mosquitto-config`, read by the exporter through `CONFIG_FILE`) maps JSON messages to metrics: a `topic` filter, `labels` (label name to topic segment index; `topic` is always a label) and `fields` (`path` into the JSON, dotted for nested objects, `metric`, `help`, `type` gauge or counter; booleans become 0/1). The exporter's ACL user needs read access to the topic (`acl`).

## Keeping the CA stable

The devices trust this CA and hold a client certificate signed by it, and cannot be updated remotely. The CA key is the Secret `shelly-mqtt-ca`: never delete it, and when the namespace moves, copy it first (a Secret of type `kubernetes.io/tls` with the `cert-manager.io/*` annotations, so cert-manager adopts it). A new CA means redoing the upload on every device. The CA Certificate sets `rotationPolicy: Never` so that a renewal keeps the key: cert-manager 1.18 and later default to `Always`, which would leave every device with a CA it no longer trusts. The namespace is zone `edge` (IoT devices connect to it), so no pod there mounts the CA key and no ServiceAccount token is mounted. The controllers with cluster-wide Secret access (cert-manager, External Secrets, Reloader) can still read it. Keep it that way.
