#!/usr/bin/env python3
"""Signs what the checker (checker.py) asks for. Holds the cosign key and reads no upstream registry.

It takes the tasks in QUEUE_DIR (tasks.py) and signs a task only if its entry is in the mirror lists and zot still holds the digest of
the task. It then signs the digest in zot with the cosign key and attaches a SLSA provenance that names the source image. The signature
carries the annotations source, source-digest and upstream-verified. A task is removed when handled; if it failed, the checker asks
again in its next pass. It never reads image content, only registry manifests.

Environment: ZOT (host:port), LISTS_DIR, QUEUE_DIR, COSIGN_KEY, COSIGN_PASSWORD, ZOT_CLIENT_CERT, ZOT_CLIENT_KEY, POLL, SIGNER_ID, HEALTH_FILE.
Logs one line of key=value pairs per task (event=image reg=... image=... status=...) and per batch.
"""
import hashlib
import json
import logging
import os
import tempfile
import time
from collections import Counter
from pathlib import Path

import registry
import tasks

log = logging.getLogger("signer")

LEVEL = {"refused": logging.WARNING, "error": logging.ERROR}  # anything else wrote to zot: info


class Refused(Exception):
    """The task asks for something the signer does not sign."""


def provenance(source: str, source_digest: str, signer: str, lists_hash: str) -> dict:
    return {
        "buildDefinition": {
            "buildType": "https://github.com/casperthygesen/talos-gitops/mirror-signer/v1",
            "externalParameters": {"source": source},
            "internalParameters": {"lists-sha256": lists_hash},
            "resolvedDependencies": [{"uri": f"oci://{source}", "digest": {"sha256": source_digest.removeprefix("sha256:")}}],
        },
        "runDetails": {"builder": {"id": signer}},
    }


class Signer:
    def __init__(self, env: dict[str, str]) -> None:
        self.zot = env["ZOT"]
        self.lists = Path(env.get("LISTS_DIR", "/lists"))
        self.queue = Path(env.get("QUEUE_DIR", "/queue"))
        self.key = env.get("COSIGN_KEY", "/keys/cosign.key")
        self.cosign_env = {"COSIGN_PASSWORD": env.get("COSIGN_PASSWORD", "")}
        # the client certificate zot maps to the identity that may write signatures; unset, cosign writes anonymously
        cert, key = env.get("ZOT_CLIENT_CERT"), env.get("ZOT_CLIENT_KEY")
        self.registry_auth = ["--registry-client-cert", cert, "--registry-client-key", key] if cert and key else []
        self.signer_id = env.get("SIGNER_ID", "mirror-signer")
        self.health = Path(env.get("HEALTH_FILE", "/tmp/last-poll"))
        self.lists_hash = hashlib.sha256(b"".join((self.lists / n).read_bytes() for n in registry.LIST_FILES)).hexdigest()

    def drain(self) -> list[tuple[str, str]]:
        """Handles every waiting task, logs it and removes it; (entry, status) of each."""
        waiting = tasks.pending(self.queue)
        if not waiting:
            return []
        listed = set(registry.entries(self.lists))
        results, counts, start = [], Counter(), time.monotonic()
        for path in waiting:
            began = time.monotonic()
            entry, status, fields = self.process(path, listed)
            where = {key: fields.pop(key) for key in ("reg", "image", "file") if key in fields}
            log.log(LEVEL.get(status, logging.INFO), registry.logfmt(event="image", **where, status=status, **fields, secs=f"{time.monotonic() - began:.1f}"))
            results.append((entry, status))
            counts[status] += 1
            path.unlink(missing_ok=True)
            self.beat()
        log.info(registry.logfmt(event="batch", tasks=len(waiting), secs=f"{time.monotonic() - start:.1f}", **counts))
        return results

    def process(self, path: Path, listed: set[str]) -> tuple[str, str, dict[str, str]]:
        """(entry, status, the fields of its log line) of one task file."""
        try:
            task = tasks.read(path)
        except ValueError as error:
            return path.name, "refused", {"file": path.name, "reason": str(error)}
        fields = {**registry.split_registry(task.ref), "digest": task.digest, "upstream": task.upstream_status}
        try:
            return task.ref, "signed", {**fields, "wrote": self.handle(task, listed)}
        except Refused as error:
            return task.ref, "refused", {**fields, "reason": str(error)}
        except Exception as error:  # one broken task must not stop the others
            return task.ref, "error", {**fields, "reason": str(error)}

    def handle(self, task: tasks.Task, listed: set[str]) -> str:
        """What was written for the task: "signature", "provenance" or both. Raises on a refusal or failure."""
        if task.ref not in listed:
            raise Refused("not in the lists")
        held = registry.digest_of(f"{self.zot}/{task.ref}")
        if held != task.digest:
            raise Refused(f"zot holds {held or 'nothing'}")
        target = f"{self.zot}/{registry.split_ref(task.ref)[0]}@{task.digest}"
        wanted = [name for name, missing in (("signature", task.missing_signature), ("provenance", task.missing_provenance)) if missing]
        log.info(registry.logfmt(event="image", **registry.split_registry(task.ref), status="signing", digest=task.digest, writing=",".join(wanted) or "nothing"))
        if task.missing_signature:
            self.sign(task, target)
        if task.missing_provenance:
            self.attest(task, target)
        return ",".join(wanted) or "nothing"

    def sign(self, task: tasks.Task, target: str) -> None:
        """Signs the digest in zot."""
        annotations = {"source": task.ref, "source-digest": task.digest, "upstream-verified": task.upstream_status}
        flags = [flag for key, value in annotations.items() for flag in ("-a", f"{key}={value}")]
        result = registry.run(["cosign", "sign", "--yes", "--key", self.key, *self.registry_auth, *flags, target], self.cosign_env)
        if result.returncode != 0:
            raise RuntimeError(f"cosign sign failed: {registry.last_line(result)}")

    def attest(self, task: tasks.Task, target: str) -> None:
        """Attaches the provenance that names the source image."""
        with tempfile.NamedTemporaryFile("w", suffix=".json") as predicate:
            json.dump(provenance(task.ref, task.digest, self.signer_id, self.lists_hash), predicate)
            predicate.flush()
            result = registry.run(["cosign", "attest", "--yes", "--key", self.key, *self.registry_auth, "--type", "slsaprovenance1",
                                   "--predicate", predicate.name, target], self.cosign_env)
        if result.returncode != 0:
            raise RuntimeError(f"cosign attest failed: {registry.last_line(result)}")

    def beat(self) -> None:
        """The probes read this file: written when the process is up, every poll and after every task."""
        self.health.write_text(str(int(time.time())))


def main() -> None:
    registry.setup_logging()
    signer = Signer(dict(os.environ))
    poll = int(os.environ.get("POLL", "5"))
    log.info(registry.logfmt(event="start", signer=signer.signer_id, zot=signer.zot, queue=signer.queue, key=signer.key,
                             auth="client-cert" if signer.registry_auth else "anonymous", poll=poll,
                             lists_entries=len(registry.entries(signer.lists)), lists_sha256=signer.lists_hash[:12]))
    while True:
        signer.beat()
        signer.drain()
        time.sleep(poll)


if __name__ == "__main__":
    main()
