#!/usr/bin/env python3
"""Signs the mirror copies in zot that the lists in LISTS_DIR name.

For every entry of the mirror lists (skopeo sync yaml) it resolves the upstream digest, checks that zot holds the same digest, verifies
the upstream signature as mirror-verify.yaml says, and signs the digest in zot with the cosign key, unless a signature of that key is
already there. It never reads image content, only registry manifests and signatures. Repeats every INTERVAL seconds; ONCE=1 runs one
pass. The signature carries the annotations source, source-digest and upstream-verified, and a SLSA provenance names the source image.

Environment: ZOT (host:port), LISTS_DIR, COSIGN_KEY, COSIGN_PUB, COSIGN_PASSWORD, ZOT_CLIENT_CERT, ZOT_CLIENT_KEY, WORKERS, INTERVAL, ONCE, DRY_RUN, HEALTH_FILE, SIGNER_ID.
"""
import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

log = logging.getLogger("signer")

LIST_FILES = ["mirrored-images.yaml", "mirrored-images-talos.yaml", "mirrored-helmcharts.yaml"]


def entries(lists_dir: Path) -> list[str]:
    """registry/repository:tag (registry/repository@digest for a digest entry) of every list entry, without duplicates."""
    refs: dict[str, None] = {}
    for name in LIST_FILES:
        for registry, data in (yaml.safe_load((lists_dir / name).read_text()) or {}).items():
            for repo, tags in (data.get("images") or {}).items():
                for tag in tags:
                    refs[f"{registry}/{repo}{'@' if str(tag).startswith('sha256:') else ':'}{tag}"] = None
    return list(refs)

PROGRESS_EVERY = 10  # entries between two progress lines of a registry


def run(cmd: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Output as bytes: a manifest is hashed as served. A command that hangs ends as exit code 124, not as an exception."""
    try:
        return subprocess.run(cmd, capture_output=True, env={**os.environ, **(env or {})}, timeout=300)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, b"", b"timed out")


def last_line(result: subprocess.CompletedProcess) -> str:
    lines = (result.stderr or result.stdout).decode(errors="replace").strip().splitlines()
    return lines[-1] if lines else ""


def digest_of(ref: str) -> str | None:
    """The digest a registry serves for the reference: the hash of its manifest (skopeo --raw returns it unchanged)."""
    result = run(["skopeo", "inspect", "--raw", f"docker://{ref}"])
    return f"sha256:{hashlib.sha256(result.stdout).hexdigest()}" if result.returncode == 0 and result.stdout else None


def upstream_verified(repo: str, digest: str, rules: Path) -> tuple[bool, str]:
    """(allowed, annotation value) from upstream_verify.py, which fails an enforced rule that does not verify."""
    with tempfile.NamedTemporaryFile("r") as out:
        result = run([sys.executable, str(Path(__file__).with_name("upstream_verify.py")), repo, digest, str(rules)], {"GITHUB_OUTPUT": out.name})
        fields = dict(line.split("=", 1) for line in out.read().splitlines() if "=" in line)
    status, rule = fields.get("status", "failed"), fields.get("rule", "")
    value = {"verified": f"verified:{rule}", "none": "no-rule"}.get(status, status)
    if result.returncode != 0:
        value = f"{value}: {(result.stdout or result.stderr).decode(errors='replace').strip()[-400:]}"
    return result.returncode == 0, value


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
        self.key = env.get("COSIGN_KEY", "/keys/cosign.key")
        self.pub = env.get("COSIGN_PUB", "/keys/cosign.pub")
        # the client certificate zot maps to the identity that may write signatures; unset, cosign writes anonymously
        cert, key = env.get("ZOT_CLIENT_CERT"), env.get("ZOT_CLIENT_KEY")
        self.registry_auth = ["--registry-client-cert", cert, "--registry-client-key", key] if cert and key else []
        self.workers = int(env.get("WORKERS", "3"))  # entries of one registry checked at the same time
        self.dry = env.get("DRY_RUN") == "1"
        self.signer_id = env.get("SIGNER_ID", "mirror-signer")
        self.health = Path(env.get("HEALTH_FILE", "/tmp/last-cycle"))
        pub = Path(self.pub)
        self.key_id = hashlib.sha256(pub.read_bytes() if pub.exists() else b"").hexdigest()
        self.lock = threading.Lock()
        self.verified: set[tuple[str, str]] = set()  # digests our own cosign verify accepted; a restart empties it
        self.lists_hash = hashlib.sha256(b"".join((self.lists / n).read_bytes() for n in LIST_FILES)).hexdigest()

    def signed(self, ref: str) -> bool:
        return run(["cosign", "verify", "--key", self.pub, ref]).returncode == 0

    def attested(self, ref: str) -> bool:
        return run(["cosign", "verify-attestation", "--key", self.pub, "--type", "slsaprovenance1", ref]).returncode == 0

    def beat(self) -> None:
        """The probes read this file: written when the process is up and after every entry."""
        self.health.write_text(str(int(time.time())))

    def mark_verified(self, known: tuple[str, str]) -> None:
        with self.lock:
            self.verified.add(known)

    def handle(self, ref: str) -> str:
        """One entry: skipped, signed, or why it was not."""
        repo = ref.split("@")[0] if "@" in ref else ref.rsplit(":", 1)[0]
        mirrored = digest_of(f"{self.zot}/{ref}")
        if mirrored is None:
            return "not in zot"
        known = (mirrored, self.key_id)
        with self.lock:
            is_verified = known in self.verified
        if is_verified:
            return "signed"
        upstream = ref.split("@")[1] if "@" in ref else digest_of(ref)
        if upstream is None:
            return "upstream digest not found"
        if upstream != mirrored:
            return f"zot holds {mirrored}, upstream is {upstream}"
        target = f"{self.zot}/{repo}@{mirrored}"
        has_signature, has_provenance = self.signed(target), self.attested(target)
        if has_signature and has_provenance:
            self.mark_verified(known)
            return "signed"
        allowed, status = upstream_verified(repo, upstream, self.lists / "mirror-verify.yaml")
        if not allowed:
            return f"upstream signature check failed ({status})"
        if self.dry:
            return "would sign"
        env = {"COSIGN_PASSWORD": os.environ.get("COSIGN_PASSWORD", "")}
        if not has_signature:
            sign = run(["cosign", "sign", "--yes", "--key", self.key, *self.registry_auth, "-a", f"source={ref}", "-a", f"source-digest={upstream}",
                        "-a", f"upstream-verified={status}", target], env)
            if sign.returncode != 0:
                return f"cosign sign failed: {last_line(sign)}"
        if not has_provenance:
            with tempfile.NamedTemporaryFile("w", suffix=".json") as predicate:
                json.dump(provenance(ref, upstream, self.signer_id, self.lists_hash), predicate)
                predicate.flush()
                attest = run(["cosign", "attest", "--yes", "--key", self.key, *self.registry_auth, "--type", "slsaprovenance1", "--predicate", predicate.name, target], env)
            if attest.returncode != 0:
                return f"cosign attest failed: {last_line(attest)}"
        self.mark_verified(known)
        return "newly signed"

    def handle_safely(self, ref: str) -> str:
        try:
            return self.handle(ref)
        except Exception as error:  # one broken entry must not stop the others
            return f"error: {error}"

    def cycle_entries(self, refs: list[str]) -> dict[str, int]:
        """The entries of one registry, `workers` at a time; results come back in list order."""
        counts: dict[str, int] = {}
        with ThreadPoolExecutor(self.workers, thread_name_prefix="entry") as pool:
            for done, (ref, result) in enumerate(zip(refs, pool.map(self.handle_safely, refs)), 1):
                bucket = result if result in ("signed", "newly signed", "not in zot", "would sign") else "refused"
                counts[bucket] = counts.get(bucket, 0) + 1
                self.beat()
                if bucket in ("refused", "newly signed", "would sign"):
                    log.info("%s: %s", ref, result)
                if done % PROGRESS_EVERY == 0 or done == len(refs):
                    log.info("%s: %d of %d entries done %s", ref.split("/")[0], done, len(refs), counts)
        return counts

    def cycle(self) -> dict[str, int]:
        """One thread per registry, and each registry gets at most `workers` requests at a time."""
        by_registry: dict[str, list[str]] = {}
        for ref in entries(self.lists):
            by_registry.setdefault(ref.split("/")[0], []).append(ref)
        log.info("cycle starts: %d entries in %d registries", sum(map(len, by_registry.values())), len(by_registry))
        with ThreadPoolExecutor(max(1, len(by_registry)), thread_name_prefix="registry") as pool:
            parts = list(pool.map(self.cycle_entries, by_registry.values()))
        counts: dict[str, int] = {}
        for part in parts:
            for bucket, n in part.items():
                counts[bucket] = counts.get(bucket, 0) + n
        return counts


def main() -> None:
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(threadName)s %(message)s")
    signer = Signer(dict(os.environ))
    signer.beat()
    interval = int(os.environ.get("INTERVAL", "600"))
    while True:
        log.info("cycle: %s", signer.cycle())
        if os.environ.get("ONCE") == "1":
            return
        time.sleep(interval)


if __name__ == "__main__":
    main()
