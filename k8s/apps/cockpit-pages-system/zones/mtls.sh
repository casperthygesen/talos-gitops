#!/bin/sh
# haproxy reads its client certificate once and the SPIFFE driver renews the files in place, so rebuild the PEM and reload (SIGUSR2) when they change.
set -eu
src=/var/run/secrets/spiffe.io
pem=/run/mtls/client.pem
build() {
  cat "$src/tls.crt" "$src/tls.key" > "$pem.new"
  mv "$pem.new" "$pem"
}
sum() { cksum "$src/tls.crt" "$src/tls.key"; }
umask 077
build
last=$(sum)
haproxy -W -db -f /etc/mtls/haproxy.cfg &
pid=$!
trap 'kill -TERM "$pid"' TERM INT
while kill -0 "$pid" 2>/dev/null; do
  sleep 60 &
  wait $! || true
  cur=$(sum)
  if [ "$cur" != "$last" ]; then
    build
    kill -USR2 "$pid"
    last=$cur
  fi
done
wait "$pid"
