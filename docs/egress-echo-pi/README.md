# Echo server for the egress gateway test

A Raspberry Pi 4 on the LAN runs `traefik/whoami`. It answers with a `RemoteAddr:` line, the source address it sees. The CronJob
`egress-test-system/egress-test` calls it and fails unless that address is an egress gateway address (192.168.1.218 or .219).
A node address, or the address of a pod, means the traffic did not leave through the gateway.

The Pi is a bootable container (fedora-bootc), built and flashed as in
[Bootable containers on the Raspberry Pi 4](https://mrguitar.net/bootable-containers-on-the-raspberry-pi-4/): the `Containerfile` here
replaces the one in the guide, and the firmware and partition resize steps of the guide apply unchanged.

- Build with `--build-arg sshpubkey="<public key>"`; the build fails without one.
- `etc/containers/systemd/whoami.container` is a Podman quadlet: the echo server starts at boot and listens on port 8080.
- The Pi has the fixed address 192.168.1.200: a UniFi fixed IP for its MAC address, outside the DHCP range (.6 to .199). The address
  is in `check.sh`, the CiliumNetworkPolicy and the CiliumEgressGatewayPolicy `egress-test` in `k8s/infra/post/`.
- Check from another LAN host: `curl http://192.168.1.200:8080/` answers with that host's own address in `RemoteAddr`.
