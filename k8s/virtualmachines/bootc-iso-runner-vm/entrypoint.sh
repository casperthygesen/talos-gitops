#!/usr/bin/bash
# Entrypoint of the runner container (the unit's /entrypoint needs dockerd, which this image does not have).
# cgroup v2 allows controllers in a child cgroup only while the cgroup has no processes of its own, so the processes of this container move
# into a child cgroup first and the controllers are then handed to the children (the step of docker:dind). Without it a nested podman, as in
# bootc-image-builder, fails with "controller `pids` is not available".
set -euo pipefail

if [[ -f /sys/fs/cgroup/cgroup.controllers ]]; then
    # a process that exits while it is moved is no failure; a controller that cannot be enabled is
    sudo -n bash -c '
        mkdir -p /sys/fs/cgroup/init
        while read -r pid; do echo "$pid" > /sys/fs/cgroup/init/cgroup.procs 2>/dev/null || true; done < /sys/fs/cgroup/cgroup.procs
        rc=0
        for c in $(cat /sys/fs/cgroup/cgroup.controllers); do
            echo "+$c" > /sys/fs/cgroup/cgroup.subtree_control || { echo "cannot enable the $c controller" >&2; rc=1; }
        done
        exit $rc
    ' || echo "cgroup delegation incomplete; nested containers may not start" >&2
fi

# podman rejects an XDG_RUNTIME_DIR that its user does not own
install -d -m 700 "$XDG_RUNTIME_DIR"
exec /home/runner/run.sh
