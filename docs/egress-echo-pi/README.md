# Echo server for the egress gateway test

A Raspberry Pi 4 on the LAN runs `traefik/whoami`. It answers with a `RemoteAddr:` line, the source address it sees. The CronJob
`egress-test-system/egress-test` calls it and fails unless that address is an egress gateway address (192.168.1.218 or .219).
A node address, or the address of a pod, means the traffic did not leave through the gateway.

The Pi is a bootable container (fedora-bootc), flashed as in
[Bootable containers on the Raspberry Pi 4](https://mrguitar.net/bootable-containers-on-the-raspberry-pi-4/). The guide uses Podman
Desktop and the Raspberry Pi Imager; the commands below are the terminal equivalents, and the firmware and resize steps are the guide's.

- CI builds the image from `images/rpi-bootc/` for arm64 (`.github/workflows/build-rpi-bootc.yaml`) and pushes it, signed keyless,
  to `ghcr.io/casperthygesen/talos-gitops/rpi-bootc`. The package is public. The image has no user and no secret.
- `images/rpi-bootc/Dockerfile` is based on `fedora-bootc:45`, as in homeserver-bootc, with passwordless sudo for `wheel` and the
  time zone of homeserver-bootc. CI builds it under QEMU, because one layer installs arm64 packages.
- The Pi shows the cockpit page full screen on its touch screen. `kiosk.service` runs `cage` (a Wayland compositor for one window) on
  tty1 as the user `kiosk`, with Chromium in `--kiosk` mode (`usr/libexec/kiosk-browser`). There is no login manager and no desktop.
  The address is the first line of `/etc/kiosk/url`. It is the cockpit's own LAN address, `192.168.1.242`, which admits `192.168.1.6-200` (see
  `k8s/apps/agents-helpers/README.md`, "Links through Omni and on the LAN"). Swiping from the screen edge goes back. To look at the screen from SSH: `journalctl -u kiosk`.
- `etc/containers/systemd/whoami.container` is a Podman quadlet: the echo server starts at boot and listens on port 8080.
- The Pi has the fixed address 192.168.1.200: a UniFi fixed IP for its MAC address, outside the DHCP range (.6 to .199). The address
  is in `k8s/infra/post/egress-test-system/check.sh`, its `networkpolicy.yaml` and
  `k8s/infra/post/cilium/ciliumegressgatewaypolicy-egress-test.yaml`.

## 1. Pull the image

```sh
sudo podman pull --arch arm64 ghcr.io/casperthygesen/talos-gitops/rpi-bootc:latest
```

## 2. Create the raw disk image

The user `core` and its SSH key come from the bootc-image-builder config, so the image stays free of keys. Save this as `config.toml`:

```toml
[[customizations.user]]
name = "core"
key = "ssh-ed25519 AAAA... you@host"
groups = ["wheel"]
```

```sh
mkdir -p output
sudo podman run --rm -it --privileged --pull=newer --security-opt label=type:unconfined_t \
  -v "$(pwd)/config.toml:/config.toml:ro" \
  -v "$(pwd)/output:/output" \
  -v /var/lib/containers/storage:/var/lib/containers/storage \
  quay.io/centos-bootc/bootc-image-builder:latest \
  --type raw --target-arch arm64 --rootfs ext4 \
  ghcr.io/casperthygesen/talos-gitops/rpi-bootc:latest
```

The image is `output/image/disk.raw`, 10 GiB (10737418240 bytes) in all, with an ext4 root partition (the fedora-bootc base has no default root file system type, so `--rootfs` is required).
It fits a 16 GB card (14.56 GiB, 15634268160 bytes). Step 5 grows the root partition to fill the card.

## 3. Flash the microSD card

Find the card with `lsblk` (below it is `/dev/sdX`; check twice, `dd` overwrites the device). Write to the whole device (`/dev/sdX`), not a partition (`/dev/sdX1`): the image contains its own partition table. The size must be the card's real size; `0B` means
the reader does not see a card. If the desktop mounted the card, unmount its partitions first.

```sh
sudo umount /dev/sdX*
echo "image: $(stat -c %s output/image/disk.raw) bytes, card: $(lsblk -bdno SIZE /dev/sdX) bytes"   # the image must be the smaller
sudo dd if=output/image/disk.raw of=/dev/sdX bs=4M status=progress conv=fsync
```

`dd` writes the whole image: 10 GiB took about 25 minutes (7 MB/s on average) on a 16 GB Class 4 microSD card.

## 4. Add the Raspberry Pi firmware

The Pi 4 needs U-Boot, the firmware and the device tree files on the EFI partition. Save this as `tmp/fetch_efi.sh` (`mkdir tmp`) and
`chmod +x tmp/fetch_efi.sh`:

```sh
#!/bin/bash
RELEASE=45
mkdir -p /tmp/efi/boot/efi
dnf download --releasever=$RELEASE --forcearch=aarch64 --destdir=/tmp/efi/ uboot-images-armv8 bcm2711-firmware bcm283x-firmware bcm283x-overlays
for rpm in /tmp/efi/*rpm; do rpm2cpio $rpm | cpio -idv -D /tmp/efi/; done
mv /tmp/efi/usr/share/uboot/rpi_arm64/u-boot.bin /tmp/efi/boot/efi/rpi-u-boot.bin
```

```sh
podman run -ti --rm -v "$(pwd)/tmp:/tmp:Z" quay.io/fedora/fedora-bootc:45 /tmp/fetch_efi.sh
```

`dnf download` (dnf5 in `fedora-bootc:45`) fetches the four RPMs without their dependencies. `:Z` relabels `tmp` for SELinux, so the container can run the script.
The result is `tmp/efi/boot/efi/rpi-u-boot.bin`.

The flashed card has three partitions: 1 EFI-SYSTEM (vfat, 501M), 2 `/boot` (1G) and 3 root. Re-insert the card (or run `sudo partprobe /dev/sdX`) and copy the files into the root of partition 1:

```sh
lsblk -f /dev/sdX
sudo mount /dev/sdX1 /mnt        # EFI-SYSTEM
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
sudo e2fsck -f /dev/sdX3
sudo resize2fs /dev/sdX3
```

## 6. Check

On the Pi: `systemctl status whoami`. From another LAN host:

```sh
curl http://192.168.1.200:8080/
```

The answer has a `RemoteAddr:` line with that host's own address.

## Updates

The disk image tracks `ghcr.io/casperthygesen/talos-gitops/rpi-bootc:latest`, which CI updates on every change to `images/rpi-bootc/`. On the Pi:

```sh
sudo bootc upgrade --apply
```
