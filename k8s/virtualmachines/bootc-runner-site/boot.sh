#!/usr/bin/bash
# Run by the cloud-init bootcmd on every boot, before github-runner-image-load.service pulls the Image= of the drop-in, from a
# copy of the ConfigMap disk of the VM (bootc-<name>-runner-site) in /run/site (the user data of a VirtualMachine is limited to 2048 bytes).
set -euo pipefail
site=/run/site

install -d /run/zot-ca
mount -o ro /dev/disk/by-id/virtio-ZOTCABUNDLE00001 /run/zot-ca
install -d /etc/github-runner /etc/containers/certs.d/192.168.1.240:5000 /etc/containers/systemd/github-runner@.container.d
cp /run/zot-ca/ca-bundle.crt /etc/github-runner/zot-ca.crt
cp /run/zot-ca/ca-bundle.crt /etc/containers/certs.d/192.168.1.240:5000/ca.crt
umount /run/zot-ca
cp "$site/10-site.conf" /etc/containers/systemd/github-runner@.container.d/10-site.conf
# the labels of a VM whose site ConfigMap has them: each runner registers with the LABELS of the config, which the seeding wrote on the first boot only
if [[ -f "$site/labels" && -f /etc/github-runner/config ]]; then
  sed -i "s/^LABELS=.*/LABELS=$(cat "$site/labels")/" /etc/github-runner/config
fi

# the client certificate of zot's identity "build", mounted where BuildKit looks for it (the key is world-readable: the runner user in the
# container is not root and the disk is only the certificate of this VM); the disk is fixed at the start of the VM, so a renewed certificate
# needs a restart (the `*RunnerVMCertificateStale` alert of the VM)
install -d /run/zot-client /etc/github-runner/zot-client
mount -o ro /dev/disk/by-id/virtio-ZOTCLIENT0000001 /run/zot-client
cp /run/zot-client/tls.crt /run/zot-client/tls.key /etc/github-runner/zot-client/
umount /run/zot-client
chmod 0644 /etc/github-runner/zot-client/tls.key
cat >/etc/containers/systemd/github-runner@.container.d/20-zot-client.conf <<'DROPIN'
[Container]
Mount=type=bind,source=/etc/github-runner/zot-client/tls.crt,destination=/etc/containers/certs.d/zot.registry-system.svc.cluster.local:5000/client.cert,ro=true
Mount=type=bind,source=/etc/github-runner/zot-client/tls.key,destination=/etc/containers/certs.d/zot.registry-system.svc.cluster.local:5000/client.key,ro=true
DROPIN

# the runner image must carry a signature of the images key: the loader fails before it pulls an unsigned one (the mirror runner only logs it, its cloud-init).
# The drop-in is in /run, written at every boot: reverting this script and restarting the VM removes the enforcement without a shell in the guest.
install -d /run/systemd/system/github-runner-image-load.service.d
cp "$site/verify-runner-image.sh" "$site/verify.conf" "$site/images.pub" /etc/github-runner/
printf '[Service]\nEnvironment=VERIFY_MODE=enforce\nExecStartPre=/usr/bin/bash /etc/github-runner/verify-runner-image.sh\n' >/run/systemd/system/github-runner-image-load.service.d/40-verify.conf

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
