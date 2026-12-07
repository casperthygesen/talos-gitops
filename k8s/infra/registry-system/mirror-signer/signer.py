#!/usr/bin/env python3
"""Signs what the checker (checker.py) asks for. Holds the cosign key and reads no upstream registry.

It takes the tasks in QUEUE_DIR (tasks.py) and signs a task only if its entry is in the mirror lists and zot still holds the digest of
the task. It then signs the digest in zot with the cosign key and attaches a SLSA provenance that names the source image. The signature
carries the annotations source, source-digest and upstream-verified. A task is removed when handled; if it failed, the checker asks
again in its next pass. It never reads image content, only registry manifests.

Environment: ZOT (host:port), LISTS_DIR, QUEUE_DIR, COSIGN_KEY, COSIGN_PASSWORD, ZOT_CLIENT_CERT, ZOT_CLIENT_KEY, POLL, SIGNER_ID, HEALTH_FILE.
"""
import hashlib
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path

import registry
import tasks

log = logging.getLogger("signer")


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
        """Handles every waiting task and removes it; (entry, result) of each."""
        listed = set(registry.entries(self.lists))
        results = []
        for path in tasks.pending(self.queue):
            results.append(self.process(path, listed))
            path.unlink(missing_ok=True)
            self.beat()
        return results

    def process(self, path: Path, listed: set[str]) -> tuple[str, str]:
        try:
            task = tasks.read(path)
        except ValueError as error:
            return path.name, f"refused: {error}"
        try:
            return task.ref, self.handle(task, listed)
        except Exception as error:  # one broken task must not stop the others
            return task.ref, f"error: {error}"

    def handle(self, task: tasks.Task, listed: set[str]) -> str:
        if task.ref not in listed:
            return f"refused: {task.ref} is not in the lists"
        if registry.digest_of(f"{self.zot}/{task.ref}") != task.digest:
            return f"refused: zot does not hold {task.digest} for {task.ref}"
        target = f"{self.zot}/{registry.split_ref(task.ref)[0]}@{task.digest}"
        if task.missing_signature:
            error = self.sign(task, target)
            if error:
                return error
        if task.missing_provenance:
            error = self.attest(task, target)
            if error:
                return error
        return "signed"

    def sign(self, task: tasks.Task, target: str) -> str | None:
        """Signs the digest in zot. Returns the error, or None."""
        annotations = {"source": task.ref, "source-digest": task.digest, "upstream-verified": task.upstream_status}
        flags = [flag for key, value in annotations.items() for flag in ("-a", f"{key}={value}")]
        result = registry.run(["cosign", "sign", "--yes", "--key", self.key, *self.registry_auth, *flags, target], self.cosign_env)
        return None if result.returncode == 0 else f"cosign sign failed: {registry.last_line(result)}"

    def attest(self, task: tasks.Task, target: str) -> str | None:
        """Attaches the provenance that names the source image. Returns the error, or None."""
        with tempfile.NamedTemporaryFile("w", suffix=".json") as predicate:
            json.dump(provenance(task.ref, task.digest, self.signer_id, self.lists_hash), predicate)
            predicate.flush()
            result = registry.run(["cosign", "attest", "--yes", "--key", self.key, *self.registry_auth, "--type", "slsaprovenance1",
                                   "--predicate", predicate.name, target], self.cosign_env)
        return None if result.returncode == 0 else f"cosign attest failed: {registry.last_line(result)}"

    def beat(self) -> None:
        """The probes read this file: written when the process is up, every poll and after every task."""
        self.health.write_text(str(int(time.time())))


def main() -> None:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
    signer = Signer(dict(os.environ))
    poll = int(os.environ.get("POLL", "5"))
    while True:
        signer.beat()
        for entry, result in signer.drain():
            log.info("%s: %s", entry, result)
        time.sleep(poll)


if __name__ == "__main__":
    main()
