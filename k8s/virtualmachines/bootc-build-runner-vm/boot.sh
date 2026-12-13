#!/usr/bin/bash
# Run by the cloud-init bootcmd on every boot, before github-runner-image-load.service pulls the Image= of the drop-in, from a
# copy of the ConfigMap disk bootc-build-runner-site in /run/site (the user data of a VirtualMachine is limited to 2048 bytes).
set -euo pipefail
site=/run/site

install -d /run/zot-ca
mount -o ro /dev/disk/by-id/virtio-ZOTCABUNDLE00001 /run/zot-ca
install -d /etc/github-runner /etc/containers/certs.d/192.168.1.240:5000 /etc/containers/systemd/github-runner@.container.d
cp /run/zot-ca/ca-bundle.crt /etc/github-runner/zot-ca.crt
cp /run/zot-ca/ca-bundle.crt /etc/containers/certs.d/192.168.1.240:5000/ca.crt
umount /run/zot-ca
cp "$site/10-site.conf" /etc/containers/systemd/github-runner@.container.d/10-site.conf

# the runner units and the loader also log to the serial console (guest-console-log): there is no exec into the guest;
# the container's own output reaches those streams only with the passthrough log driver
for u in github-runner@ github-runner-image-load; do
  install -d "/etc/systemd/system/$u.service.d"
  printf '[Service]\nStandardOutput=journal+console\nStandardError=journal+console\n' >"/etc/systemd/system/$u.service.d/30-console.conf"
done
printf '[Container]\nLogDriver=passthrough\n' >/etc/containers/systemd/github-runner@.container.d/30-console.conf

# chronyd polls the addresses it resolved at start long after Cilium forgets the DNS answer, so the policy allows
# Cloudflare's fixed NTP addresses by CIDR and chronyd uses only those instead of Fedora's pool.
sed -i -e '/^pool /d' -e '/^server 162\.159\.200\./d' /etc/chrony.conf
printf 'server 162.159.200.1 iburst\nserver 162.159.200.123 iburst\n' >>/etc/chrony.conf

restorecon -R /etc/github-runner /etc/containers /etc/systemd/system /etc/chrony.conf || true
systemctl daemon-reload
systemctl try-restart chronyd || true
