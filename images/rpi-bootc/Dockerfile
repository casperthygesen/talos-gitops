# syntax=docker/dockerfile:1.29@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Raspberry Pi 4 bootc image: a full-screen browser (cage, a one-window Wayland compositor, and Chromium) on the touch screen that shows the
# cockpit page, plus the echo server quadlet of the egress gateway test (docs/egress-echo-pi/README.md). No login manager and no desktop.
# The user and the SSH key come from the bootc-image-builder config when the disk is made.
FROM quay.io/fedora/fedora-bootc:45
# The one layer that runs arm64 code, so the amd64 runner needs QEMU (setup-qemu-action in the workflow).
# Repos pinned to dl.fedoraproject.org instead of the metalinks: the private runners reach that host (k8s/apps/arc-runner/networkpolicy.yaml).
# hadolint ignore=DL3041
RUN mkdir -p /etc/dnf/repos.override.d && printf '%s\n' \
      '[fedora]' 'metalink=' 'baseurl=https://dl.fedoraproject.org/pub/fedora/linux/releases/$releasever/Everything/$basearch/os/' \
      '[updates]' 'metalink=' 'baseurl=https://dl.fedoraproject.org/pub/fedora/linux/updates/$releasever/Everything/$basearch/' \
      '[updates-archive]' 'enabled=0' \
    > /etc/dnf/repos.override.d/50-mirror.repo \
    && dnf install -y --setopt=tsflags=nodocs cage chromium mesa-dri-drivers xkeyboard-config \
      dejavu-sans-fonts google-noto-sans-fonts google-noto-color-emoji-fonts \
    && dnf clean all \
    && rm /etc/dnf/repos.override.d/50-mirror.repo
COPY etc/containers/ /etc/containers/
COPY etc/kiosk/ /etc/kiosk/
COPY etc/pam.d/cage /etc/pam.d/cage
COPY --chmod=0440 etc/sudoers.d/wheel-sudo /etc/sudoers.d/wheel-sudo
COPY usr/ /usr/
RUN systemctl set-default graphical.target && systemctl enable kiosk.service
