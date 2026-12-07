#!/usr/bin/env python3
"""Decides which mirror copies in zot need a signature, and asks the signer (signer.py) for it. Holds no key.

For every entry of the mirror lists it resolves the upstream digest, checks that zot holds the same digest, and looks for the signature and
the provenance of the images key. When one is missing it verifies the upstream signature as mirror-verify.yaml says and writes a task
(tasks.py) to QUEUE_DIR. Repeats every INTERVAL seconds; ONCE=1 runs one pass.

Environment: ZOT (host:port), LISTS_DIR, QUEUE_DIR, COSIGN_PUB, WORKERS, INTERVAL, ONCE, DRY_RUN, HEALTH_FILE.
Logs one line of key=value pairs per entry (event=image reg=... image=... status=...), per registry and per cycle.
"""
import hashlib
import logging
import os
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import registry
import tasks

log = logging.getLogger("checker")

# The status of an entry, as handle() returns it and the log line shows it (status=...).
SIGNED, QUEUED, WAITING, NOT_IN_ZOT, WOULD_SIGN, REFUSED, ERROR = "signed", "queued", "waiting", "not_in_zot", "would_sign", "refused", "error"

Result = tuple[str, dict[str, str]]  # (status, the fields of its log line)

# debug: nothing to do; info: asks for a change; warning: needs a look
LEVEL = {SIGNED: logging.DEBUG, NOT_IN_ZOT: logging.WARNING, REFUSED: logging.WARNING, ERROR: logging.ERROR}


def upstream_verified(repo: str, digest: str, rules: Path) -> tuple[bool, str]:
    """(allowed, annotation value) from upstream_verify.py, which fails an enforced rule that does not verify."""
    with tempfile.NamedTemporaryFile("r") as out:
        result = registry.run([sys.executable, str(Path(__file__).with_name("upstream_verify.py")), repo, digest, str(rules)], {"GITHUB_OUTPUT": out.name})
        fields = dict(line.split("=", 1) for line in out.read().splitlines() if "=" in line)
    status, rule = fields.get("status", "failed"), fields.get("rule", "")
    value = {"verified": f"verified:{rule}", "none": "no-rule"}.get(status, status)
    if result.returncode != 0:
        value = f"{value}: {(result.stdout or result.stderr).decode(errors='replace').strip()[-400:]}"
    return result.returncode == 0, value


class Checker:
    def __init__(self, env: dict[str, str]) -> None:
        self.zot = env["ZOT"]
        self.lists = Path(env.get("LISTS_DIR", "/lists"))
        self.queue = Path(env.get("QUEUE_DIR", "/queue"))
        self.pub = env.get("COSIGN_PUB", "/keys/cosign.pub")
        self.workers = int(env.get("WORKERS", "3"))  # entries of one registry checked at the same time
        self.dry = env.get("DRY_RUN") == "1"
        self.health = Path(env.get("HEALTH_FILE", "/tmp/last-cycle"))
        pub = Path(self.pub)
        self.key_id = hashlib.sha256(pub.read_bytes() if pub.exists() else b"").hexdigest()
        self.lock = threading.Lock()
        self.verified: set[tuple[str, str]] = set()  # (zot digest, key id) that carried both the signature and the provenance; a restart empties it

    # --- one entry -------------------------------------------------------------------------------------------------------

    def handle(self, ref: str) -> Result:
        """One entry: signed, queued for signing, not in zot, or why it was refused."""
        repo, pinned = registry.split_ref(ref)
        mirrored = registry.digest_of(f"{self.zot}/{ref}")
        if mirrored is None:
            return NOT_IN_ZOT, {}
        known = (mirrored, self.key_id)
        if self.is_verified(known):
            return SIGNED, {"digest": mirrored, "cached": "true"}

        upstream = pinned or registry.digest_of(ref)
        if upstream is None:
            return REFUSED, {"digest": mirrored, "reason": "upstream digest not found"}
        if upstream != mirrored:
            return REFUSED, {"digest": mirrored, "upstream_digest": upstream, "reason": "zot and upstream digests differ"}

        target = f"{self.zot}/{repo}@{mirrored}"
        has_signature, has_provenance = self.signed(target), self.attested(target)
        if has_signature and has_provenance:
            self.mark_verified(known)
            return SIGNED, {"digest": mirrored}

        allowed, status = upstream_verified(repo, upstream, self.lists / "mirror-verify.yaml")
        missing = ",".join(name for name, present in (("signature", has_signature), ("provenance", has_provenance)) if not present)
        fields = {"digest": mirrored, "missing": missing, "upstream": status}
        if not allowed:
            return REFUSED, {**fields, "reason": "upstream signature check failed"}
        if self.dry:
            return WOULD_SIGN, fields
        written = tasks.write(self.queue, tasks.Task(ref, mirrored, status, not has_signature, not has_provenance))
        return (QUEUED if written else WAITING), fields

    def signed(self, target: str) -> bool:
        return registry.run(["cosign", "verify", "--key", self.pub, target]).returncode == 0

    def attested(self, target: str) -> bool:
        return registry.run(["cosign", "verify-attestation", "--key", self.pub, "--type", "slsaprovenance1", target]).returncode == 0

    def is_verified(self, known: tuple[str, str]) -> bool:
        with self.lock:
            return known in self.verified

    def mark_verified(self, known: tuple[str, str]) -> None:
        with self.lock:
            self.verified.add(known)

    # --- a pass over all entries -----------------------------------------------------------------------------------------

    def cycle(self) -> dict[str, int]:
        """One thread per registry, and each registry gets at most `workers` requests at a time."""
        by_registry: dict[str, list[str]] = {}
        for ref in registry.entries(self.lists):
            by_registry.setdefault(ref.split("/")[0], []).append(ref)
        start = time.monotonic()
        log.info(registry.logfmt(event="cycle_start", entries=sum(map(len, by_registry.values())), registries=len(by_registry)))
        counts: Counter = Counter()
        with ThreadPoolExecutor(max(1, len(by_registry)), thread_name_prefix="registry") as pool:
            for part in pool.map(self.cycle_entries, by_registry.values()):
                counts.update(part)
        log.info(registry.logfmt(event="cycle_done", secs=round(time.monotonic() - start), **counts))
        return dict(counts)

    def cycle_entries(self, refs: list[str]) -> Counter:
        """The entries of one registry, `workers` at a time; one line per entry when it finishes, and one for the registry."""
        counts: Counter = Counter()
        start = time.monotonic()
        with ThreadPoolExecutor(self.workers, thread_name_prefix="entry") as pool:
            futures = {pool.submit(self.handle_safely, ref): (ref, time.monotonic()) for ref in refs}
            for future in as_completed(futures):
                (ref, submitted), (status, fields) = futures[future], future.result()
                counts[status] += 1
                self.beat()
                log.log(LEVEL.get(status, logging.INFO), registry.logfmt(event="image", **registry.split_registry(ref), status=status, **fields,
                                         secs=f"{time.monotonic() - submitted:.1f}"))
        log.log(logging.DEBUG if set(counts) <= {SIGNED} else logging.INFO,
                registry.logfmt(event="registry", reg=refs[0].split("/")[0], entries=len(refs), secs=round(time.monotonic() - start), **counts))
        return counts

    def handle_safely(self, ref: str) -> Result:
        try:
            return self.handle(ref)
        except Exception as error:  # one broken entry must not stop the others
            return ERROR, {"reason": str(error)}

    def beat(self) -> None:
        """The probes read this file: written when the process is up and after every entry."""
        self.health.write_text(str(int(time.time())))


def main() -> None:
    registry.setup_logging()
    checker = Checker(dict(os.environ))
    checker.beat()
    interval = int(os.environ.get("INTERVAL", "600"))
    log.info(registry.logfmt(event="start", zot=checker.zot, key=checker.pub, key_sha256=checker.key_id[:12], workers=checker.workers,
                             interval=interval, dry_run=str(checker.dry).lower()))
    while True:
        checker.cycle()
        if os.environ.get("ONCE") == "1":
            return
        log.debug(registry.logfmt(event="sleep", secs=interval))
        time.sleep(interval)


if __name__ == "__main__":
    main()
