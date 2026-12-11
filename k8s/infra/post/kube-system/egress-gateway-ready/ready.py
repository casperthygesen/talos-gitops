#!/usr/bin/env python3
"""Keeps portableinfo.cloud/egress-gateway-ready=true on the gateway nodes that have been Ready for 120 s and are not cordoned.

Runs on every Node event and every 10 s, because the hold expires without an event. With no such node the labels stay:
a gateway that may fail beats none.
"""
import json
import os
import ssl
import threading
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ROLE = "portableinfo.cloud/egress-gateway"
LABEL = "portableinfo.cloud/egress-gateway-ready"
HOLD = 120
NODES = "/api/v1/nodes"
CILIUM_NODES = "/apis/cilium.io/v2/ciliumnodes"
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
HEARTBEAT = Path("/work/alive")


def log(message):
    print(f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ} {message}", flush=True)


class Api:
    """The few Kubernetes API calls the loop needs."""

    def __init__(self, base, context, token_file):
        self.base, self.context, self.token_file = base, context, token_file

    @classmethod
    def in_cluster(cls):
        host, port = os.environ["KUBERNETES_SERVICE_HOST"], os.environ["KUBERNETES_SERVICE_PORT"]
        context = ssl.create_default_context(cafile=SERVICE_ACCOUNT / "ca.crt")
        return cls(f"https://{host}:{port}", context, SERVICE_ACCOUNT / "token")

    def open(self, path, method="GET", body=None, timeout=10):
        request = urllib.request.Request(
            self.base + path,
            method=method,
            data=json.dumps(body).encode() if body else None,
            # the projected token is rotated, so it is read on every call
            headers={"Authorization": "Bearer " + self.token_file.read_text().strip(), "Content-Type": "application/merge-patch+json"},
        )
        return urllib.request.urlopen(request, context=self.context, timeout=timeout)

    def gateways(self):
        with self.open(f"{NODES}?labelSelector={ROLE}") as response:
            return [Gateway.from_node(node) for node in json.load(response)["items"]]

    def watch(self):
        """Yields one line per Node event until the server ends the watch."""
        with self.open(f"{NODES}?labelSelector={ROLE}&watch=true&timeoutSeconds=3600", timeout=3700) as response:
            yield from response

    def set_label(self, resource, name, value):
        """A value of None removes the label."""
        self.open(f"{resource}/{name}", "PATCH", {"metadata": {"labels": {LABEL: value}}}).close()


@dataclass
class Gateway:
    name: str
    ready: bool
    ready_since: datetime
    cordoned: bool
    labelled: bool

    @classmethod
    def from_node(cls, node):
        condition = next(c for c in node["status"]["conditions"] if c["type"] == "Ready")
        return cls(
            name=node["metadata"]["name"],
            ready=condition["status"] == "True",
            ready_since=datetime.fromisoformat(condition["lastTransitionTime"]),
            cordoned=bool(node["spec"].get("unschedulable")),
            labelled=node["metadata"].get("labels", {}).get(LABEL) == "true",
        )

    def eligible(self):
        ready_for = (datetime.now(timezone.utc) - self.ready_since).total_seconds()
        return self.ready and not self.cordoned and ready_for >= HOLD


def sync(api, gateway):
    if gateway.eligible() and not gateway.labelled:
        log(f"{gateway.name}: eligible")
        # the Cilium agent copies the Node labels to the CiliumNode
        api.set_label(NODES, gateway.name, "true")
    elif not gateway.eligible() and gateway.labelled:
        log(f"{gateway.name}: not eligible")
        # the agent of a dead node cannot clear its CiliumNode; the Node keeps the label until that worked, so the next pass retries
        api.set_label(CILIUM_NODES, gateway.name, None)
        api.set_label(NODES, gateway.name, None)


def reconcile(api):
    gateways = api.gateways()
    if not any(gateway.eligible() for gateway in gateways):
        return
    for gateway in gateways:
        try:
            sync(api, gateway)
        except Exception as error:
            log(f"{gateway.name}: {error}")


def watch_nodes(api, wake):
    """Wakes the main loop on every Node event; the API server ends a watch now and then, so it is restarted after a pause."""
    while True:
        try:
            for _ in api.watch():
                wake.set()
        except Exception as error:
            log(f"watch: {error}")
        time.sleep(5)


def main():
    api, wake = Api.in_cluster(), threading.Event()
    threading.Thread(target=watch_nodes, args=(api, wake), daemon=True).start()
    while True:
        try:
            reconcile(api)
        except Exception as error:
            log(f"reconcile: {error}")
        HEARTBEAT.touch()
        wake.wait(10)
        wake.clear()


if __name__ == "__main__":
    main()
