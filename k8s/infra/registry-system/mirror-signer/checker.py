#!/usr/bin/env python3
"""Decides which mirror copies in zot need a signature, and asks the signer (signer.py) for it. Holds no key.

For every entry of the mirror lists it resolves the upstream digest, checks that zot holds the same digest, and looks for the signature and
the provenance of the images key. When one is missing it verifies the upstream signature as mirror-verify.yaml says and writes a task
(tasks.py) to QUEUE_DIR. Repeats every INTERVAL seconds; ONCE=1 runs one pass.

Environment: ZOT (host:port), LISTS_DIR, QUEUE_DIR, COSIGN_PUB, WORKERS, INTERVAL, ONCE, DRY_RUN, HEALTH_FILE, LOG_LEVEL.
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

PROGRESS_EVERY = 10  # entries between two progress lines of a registry

# What handle() returns for an entry that needs no attention. Any other result is a refusal with its reason.
SIGNED, QUEUED, NOT_IN_ZOT, WOULD_SIGN = "signed", "queued", "not in zot", "would sign"
REFUSED = "refused"
LOGGED = (REFUSED, NOT_IN_ZOT)  # results cycle_entries() logs by entry; handle() logs what it queues


def summary(counts: Counter) -> str:
    """"135 signed, 2 not in zot, 1 queued": largest first."""
    return ", ".join(f"{n} {result}" for result, n in counts.most_common()) or "no entries"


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

    def handle(self, ref: str) -> str:
        """One entry: skipped, queued for signing, or why it was refused."""
        repo, pinned = registry.split_ref(ref)
        mirrored = registry.digest_of(f"{self.zot}/{ref}")
        if mirrored is None:
            return NOT_IN_ZOT
        known = (mirrored, self.key_id)
        if self.is_verified(known):
            log.debug("%s: %s already seen signed and attested", ref, mirrored)
            return SIGNED

        upstream = pinned or registry.digest_of(ref)
        if upstream is None:
            return "upstream digest not found"
        if upstream != mirrored:
            return f"zot holds {mirrored}, upstream is {upstream}"

        target = f"{self.zot}/{repo}@{mirrored}"
        has_signature, has_provenance = self.signed(target), self.attested(target)
        if has_signature and has_provenance:
            self.mark_verified(known)
            log.debug("%s: %s is signed and attested", ref, mirrored)
            return SIGNED

        allowed, status = upstream_verified(repo, upstream, self.lists / "mirror-verify.yaml")
        if not allowed:
            return f"upstream signature check failed ({status})"
        missing = " and ".join(name for name, present in (("signature", has_signature), ("provenance", has_provenance)) if not present)
        if self.dry:
            log.info("%s: would ask for the %s of %s (upstream %s)", ref, missing, mirrored, status)
            return WOULD_SIGN
        if tasks.write(self.queue, tasks.Task(ref, mirrored, status, not has_signature, not has_provenance)):
            log.info("%s: asked the signer for the %s of %s (upstream %s)", ref, missing, mirrored, status)
        else:
            log.info("%s: the %s of %s still waits for the signer", ref, missing, mirrored)
        return QUEUED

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
        log.info("cycle starts: %d entries in %d registries", sum(map(len, by_registry.values())), len(by_registry))
        counts: Counter = Counter()
        with ThreadPoolExecutor(max(1, len(by_registry)), thread_name_prefix="registry") as pool:
            for part in pool.map(self.cycle_entries, by_registry.values()):
                counts.update(part)
        log.info("cycle done in %ds: %s", time.monotonic() - start, summary(counts))
        return dict(counts)

    def cycle_entries(self, refs: list[str]) -> Counter:
        """The entries of one registry, `workers` at a time; each is logged when it finishes, not in list order."""
        counts: Counter = Counter()
        with ThreadPoolExecutor(self.workers, thread_name_prefix="entry") as pool:
            futures = {pool.submit(self.handle_safely, ref): ref for ref in refs}
            for done, future in enumerate(as_completed(futures), 1):
                ref, result = futures[future], future.result()
                bucket = result if result in (SIGNED, QUEUED, NOT_IN_ZOT, WOULD_SIGN) else REFUSED
                counts[bucket] += 1
                self.beat()
                if bucket in LOGGED:
                    log.log(logging.WARNING if bucket == REFUSED else logging.INFO, "%s: %s", ref, result)
                if done % PROGRESS_EVERY == 0 or done == len(refs):
                    log.info("%s: %d of %d entries done (%s)", ref.split("/")[0], done, len(refs), summary(counts))
        return counts

    def handle_safely(self, ref: str) -> str:
        try:
            return self.handle(ref)
        except Exception as error:  # one broken entry must not stop the others
            return f"error: {error}"

    def beat(self) -> None:
        """The probes read this file: written when the process is up and after every entry."""
        self.health.write_text(str(int(time.time())))


def main() -> None:
    registry.setup_logging()
    checker = Checker(dict(os.environ))
    checker.beat()
    interval = int(os.environ.get("INTERVAL", "600"))
    log.info("checker: zot %s, key %s (sha256 %s), %d workers per registry, every %ds%s",
             checker.zot, checker.pub, checker.key_id[:12], checker.workers, interval, ", dry run" if checker.dry else "")
    while True:
        checker.cycle()
        if os.environ.get("ONCE") == "1":
            return
        log.info("next cycle in %ds", interval)
        time.sleep(interval)


if __name__ == "__main__":
    main()
