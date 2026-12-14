# shellcheck shell=bash disable=SC2154 # sourced by boot.sh, which sets `site`
# Sourced by boot.sh (the shared first-boot script of the bootc runner VMs): the steps of this VM.
install -d -o 1001 -g 1001 /var/lib/github-runner/1/bib
