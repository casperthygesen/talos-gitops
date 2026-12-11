# Raspberry Pi 4 bootc image with the echo server quadlet of the egress gateway test (docs/egress-echo-pi/README.md). Only COPY layers: building for arm64 on an
# amd64 runner runs no foreign binary. The user and the SSH key come from the bootc-image-builder config when the disk is made.
FROM quay.io/fedora/fedora-bootc:45@sha256:a99265d702df17cbd31f96d0a3af48258cc8aa8df7023ec701c2a4d7c5ffda58
COPY etc/containers/ /etc/containers/
COPY --chmod=0440 etc/sudoers.d/wheel-sudo /etc/sudoers.d/wheel-sudo
COPY usr/ /usr/
