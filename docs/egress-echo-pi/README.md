# Echo server for the egress gateway test

A Raspberry Pi 4 on the LAN runs `traefik/whoami`. It answers with a `RemoteAddr:` line, the source address it sees. The CronJob
`egress-test-system/egress-test` calls it and fails unless that address is an egress gateway address (192.168.1.218 or .219).
A node address, or the address of a pod, means the traffic did not leave through the gateway.

The Pi is a bootable container (fedora-bootc), built and flashed as in
[Bootable containers on the Raspberry Pi 4](https://mrguitar.net/bootable-containers-on-the-raspberry-pi-4/). The guide uses Podman
Desktop and the Raspberry Pi Imager; the commands below are the terminal equivalents, and the firmware and resize steps are the guide's.

- `Containerfile` is based on `fedora-bootc:45`, as in homeserver-bootc. It installs Cockpit, sets the time zone and passwordless sudo for `wheel`
  (both as in homeserver-bootc), and adds the user `core` with your SSH key (the build fails without `sshpubkey`).
- `etc/containers/systemd/whoami.container` is a Podman quadlet: the echo server starts at boot and listens on port 8080.
- The Pi has the fixed address 192.168.1.200: a UniFi fixed IP for its MAC address, outside the DHCP range (.6 to .199). The address
  is in `k8s/infra/post/egress-test-system/check.sh`, its `networkpolicy.yaml` and
  `k8s/infra/post/cilium/ciliumegressgatewaypolicy-egress-test.yaml`.

## 1. Build the image

Run from `docs/egress-echo-pi`. `sudo` puts the image in root's storage, where bootc-image-builder reads it. On an x86 host, `--arch arm64`
needs `qemu-user-static`.

```sh
sudo podman build --arch arm64 --build-arg sshpubkey="$(cat ~/.ssh/id_ed25519.pub)" -t localhost/egress-echo-pi:latest .
```

## 2. Create the raw disk image

```sh
mkdir -p output
sudo podman run --rm -it --privileged --pull=newer --security-opt label=type:unconfined_t \
  -v "$(pwd)/output:/output" \
  -v /var/lib/containers/storage:/var/lib/containers/storage \
  quay.io/centos-bootc/bootc-image-builder:latest \
  --type raw --target-arch arm64 localhost/egress-echo-pi:latest
```

The image is `output/image/disk.raw`, with a 10 GB root partition.

## 3. Flash the microSD card

Find the card with `lsblk` (below it is `/dev/sdX`; check twice, `dd` overwrites the device).

```sh
sudo dd if=output/image/disk.raw of=/dev/sdX bs=4M status=progress conv=fsync
```

## 4. Add the Raspberry Pi firmware

The Pi 4 needs U-Boot, the firmware and the device tree files on the EFI partition. Save this as `tmp/fetch_efi.sh` (`mkdir tmp`) and
`chmod +x tmp/fetch_efi.sh`:

```sh
#!/bin/bash
RELEASE=45
mkdir -p /tmp/efi/boot/efi
dnf install -y --downloadonly --release=$RELEASE --forcearch=aarch64 --destdir=/tmp/efi/ uboot-images-armv8 bcm283x-firmware bcm283x-overlays
for rpm in /tmp/efi/*rpm; do rpm2cpio $rpm | cpio -idv -D /tmp/efi/; done
mv /tmp/efi/usr/share/uboot/rpi_arm64/u-boot.bin /tmp/efi/boot/efi/rpi-u-boot.bin
```

```sh
podman run -ti --rm -v "$(pwd)/tmp:/tmp" quay.io/fedora/fedora-bootc:45 /tmp/fetch_efi.sh
```

Re-insert the card, find its FAT partition (the small one with the label `EFI-SYSTEM`), and copy the files into its root:

```sh
lsblk -f /dev/sdX
sudo mount /dev/sdX2 /mnt        # the vfat partition from lsblk
sudo cp -r tmp/efi/boot/efi/. /mnt/
sudo umount /mnt
```

## 5. Boot and use the whole card

Put the card in the Pi and power it on. Log in with `ssh core@192.168.1.200`, then grow the root partition:

```sh
sudo growpart /dev/mmcblk0 3
```

A mounted root file system cannot be resized: shut the Pi down, put the card in the workstation and run (`/dev/sdX3` is the root partition):

```sh
sudo resize2fs /dev/sdX3
```

## 6. Check

On the Pi: `systemctl status whoami`. From another LAN host:

```sh
curl http://192.168.1.200:8080/
```

The answer has a `RemoteAddr:` line with that host's own address.

## Updates

Push a new build to a registry and switch the Pi to it; later pushes of the same tag update it with `bootc upgrade`:

```sh
sudo bootc switch <registry>/<user>/<image>:<tag>
```
