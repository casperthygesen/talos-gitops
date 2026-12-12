# Raspberry Pi 4 bootc image with the echo server quadlet of the egress gateway test (docs/egress-echo-pi/README.md). Only COPY layers: building for arm64 on an
# amd64 runner runs no foreign binary. The user and the SSH key come from the bootc-image-builder config when the disk is made.
FROM quay.io/fedora/fedora-bootc:46@sha256:7269f6ae6a2904beb54781759d566a40e59331631e7dbed08beadb8c2797b8fd
COPY etc/containers/ /etc/containers/
COPY --chmod=0440 etc/sudoers.d/wheel-sudo /etc/sudoers.d/wheel-sudo
COPY usr/ /usr/
