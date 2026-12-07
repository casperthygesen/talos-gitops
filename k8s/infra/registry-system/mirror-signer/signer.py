#!/usr/bin/env python3
"""Signs the mirror copies in zot that the mirror lists name.

One worker per registry goes through its entries one after the other. A copy in zot that carries the signature and the provenance of
our key is done. Otherwise zot must hold the digest upstream serves, the upstream signature is checked as mirror-verify.yaml says
(upstream_verify.py), and what is missing is signed and attested.
It reads manifests and signatures, never image content. Repeats every INTERVAL seconds; ONCE=1 runs one pass, DRY_RUN=1 signs nothing.

Every line is "<UTC timestamp> [<LEVEL>] [signer] event=... key=value ...", and every level is printed:
  DEBUG  the copy is already signed
  INFO   something was signed, or a pass started or ended
  WARN   the copy is not in zot, or it was refused (digest differs, upstream signature not verified)
  ERROR  a command failed

Environment: ZOT (host:port), LISTS_DIR, COSIGN_KEY, COSIGN_PUB, COSIGN_PASSWORD, ZOT_CLIENT_CERT, ZOT_CLIENT_KEY, SIGNER_ID, INTERVAL,
ONCE, DRY_RUN, HEALTH_FILE.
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
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

log = logging.getLogger("signer")

LIST_FILES = ["mirrored-images.yaml", "mirrored-images-talos.yaml", "mirrored-helmcharts.yaml"]
LEVEL = {"signed": logging.DEBUG, "not_in_zot": logging.WARNING, "refused": logging.WARNING, "error": logging.ERROR}  # anything else: info


def entries(lists: Path) -> list[str]:
    """registry/repository:tag (registry/repository@digest for a digest entry) of every list entry, without duplicates."""
    refs: dict[str, None] = {}
    for name in LIST_FILES:
        for registry, data in (yaml.safe_load((lists / name).read_text()) or {}).items():
            for repo, tags in (data.get("images") or {}).items():
                for tag in tags:
                    refs[f"{registry}/{repo}{'@' if str(tag).startswith('sha256:') else ':'}{tag}"] = None
    return list(refs)


def run(cmd: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Output as bytes: a manifest is hashed as served. A command that hangs ends as exit code 124."""
    try:
        return subprocess.run(cmd, capture_output=True, env={**os.environ, **(env or {})}, timeout=300)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, b"", b"timed out")


def last_line(result: subprocess.CompletedProcess) -> str:
    lines = (result.stderr or result.stdout).decode(errors="replace").strip().splitlines()
    return lines[-1] if lines else f"exit code {result.returncode}, no output"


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


def logfmt(**fields: object) -> str:
    """key=value pairs; a value with a space, a quote, an = or a control character is quoted, so it stays in its field and its line."""
    def value(v: object) -> str:
        text = str(v)
        return json.dumps(text) if not text or any(c in ' "=' or not c.isprintable() for c in text) else text
    return " ".join(f"{key}={value(v)}" for key, v in fields.items() if v is not None)


class Signer:
    def __init__(self, env: dict[str, str]) -> None:
        self.zot = env["ZOT"]
        self.lists = Path(env.get("LISTS_DIR", "/lists"))
        self.key = env.get("COSIGN_KEY", "/keys/cosign.key")
        self.pub = env.get("COSIGN_PUB", "/keys/cosign.pub")
        self.cosign_env = {"COSIGN_PASSWORD": env.get("COSIGN_PASSWORD", "")}
        # the client certificate zot maps to the identity that may write signatures; unset, cosign writes anonymously
        cert, key = env.get("ZOT_CLIENT_CERT"), env.get("ZOT_CLIENT_KEY")
        self.registry_auth = ["--registry-client-cert", cert, "--registry-client-key", key] if cert and key else []
        self.signer_id = env.get("SIGNER_ID", "mirror-signer")
        self.dry = env.get("DRY_RUN") == "1"
        self.health = Path(env.get("HEALTH_FILE", "/tmp/last-entry"))
        self.signed: set[str] = set()  # repo@digest in zot seen with both signature and provenance (both live per repository); a restart empties it
        self.lock = threading.Lock()  # the registry workers share self.signed

    def check(self, ref: str) -> tuple[str, dict[str, str]]:
        """(status, the fields of its log line) of one entry; signs what is missing."""
        repo = ref.split("@")[0] if "@" in ref else ref.rsplit(":", 1)[0]
        mirrored = digest_of(f"{self.zot}/{ref}")
        if mirrored is None:
            return "not_in_zot", {}
        target = f"{self.zot}/{repo}@{mirrored}"
        with self.lock:
            if target in self.signed:
                return "signed", {"digest": mirrored, "cached": "true"}

        missing = [name for name, cmd in (("signature", ["cosign", "verify", "--key", self.pub, target]),
                                          ("provenance", ["cosign", "verify-attestation", "--key", self.pub, "--type", "slsaprovenance1", target]))
                   if run(cmd).returncode != 0]
        if not missing:
            with self.lock:
                self.signed.add(target)
            return "signed", {"digest": mirrored}

        # only a copy that is about to be signed needs upstream: the signature vouches that it is what upstream serves
        upstream = ref.split("@")[1] if "@" in ref else digest_of(ref)
        if upstream != mirrored:
            return "refused", {"digest": mirrored, "missing": ",".join(missing), "upstream_digest": upstream or "not found",
                               "reason": "zot and upstream digests differ"}

        allowed, status = upstream_verified(repo, upstream, self.lists / "mirror-verify.yaml")
        fields = {"digest": mirrored, "missing": ",".join(missing), "upstream": status}
        if not allowed:
            return "refused", {**fields, "reason": "upstream signature not verified"}
        if self.dry:
            return "would_sign", fields
        if "signature" in missing:
            annotations = {"source": ref, "source-digest": mirrored, "upstream-verified": status}
            flags = [flag for key, value in annotations.items() for flag in ("-a", f"{key}={value}")]
            result = run(["cosign", "sign", "--yes", "--key", self.key, *self.registry_auth, *flags, target], self.cosign_env)
            if result.returncode != 0:
                return "error", {**fields, "reason": f"cosign sign: {last_line(result)}"}
        if "provenance" in missing:
            with tempfile.NamedTemporaryFile("w", suffix=".json") as predicate:
                json.dump(provenance(ref, mirrored, self.signer_id, self.lists_hash()), predicate)
                predicate.flush()
                result = run(["cosign", "attest", "--yes", "--key", self.key, *self.registry_auth, "--type", "slsaprovenance1",
                              "--predicate", predicate.name, target], self.cosign_env)
            if result.returncode != 0:
                return "error", {**fields, "reason": f"cosign attest: {last_line(result)}"}
        return "wrote", fields

    def lists_hash(self) -> str:
        return hashlib.sha256(b"".join((self.lists / name).read_bytes() for name in LIST_FILES)).hexdigest()

    def cycle(self) -> Counter:
        """One worker per registry, so a slow registry does not hold up the others; each goes through its entries one after the other."""
        by_registry: dict[str, list[str]] = {}
        for ref in entries(self.lists):
            by_registry.setdefault(ref.partition("/")[0], []).append(ref)
        counts, start = Counter(), time.monotonic()
        log.info(logfmt(event="cycle_start", entries=sum(map(len, by_registry.values())), registries=len(by_registry)))
        with ThreadPoolExecutor(max(1, len(by_registry))) as pool:
            for part in pool.map(self.cycle_registry, by_registry.values()):
                counts.update(part)
        log.info(logfmt(event="cycle_done", secs=round(time.monotonic() - start), **counts))
        return counts

    def cycle_registry(self, refs: list[str]) -> Counter:
        counts = Counter()
        for ref in refs:
            began = time.monotonic()
            try:
                status, fields = self.check(ref)
            except Exception as error:  # one broken entry must not stop the others
                status, fields = "error", {"reason": str(error)}
            counts[status] += 1
            reg, _, image = ref.partition("/")
            log.log(LEVEL.get(status, logging.INFO), logfmt(event="image", reg=reg, image=image, status=status, **fields,
                                                            secs=f"{time.monotonic() - began:.1f}"))
            self.health.write_text(str(int(time.time())))
        return counts


def main() -> None:
    logging.addLevelName(logging.WARNING, "WARN")
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] [%(name)s] %(message)s", "%Y-%m-%dT%H:%M:%SZ"))
    handler.formatter.converter = time.gmtime
    logging.basicConfig(level=logging.DEBUG, handlers=[handler])  # nothing is filtered
    signer = Signer(dict(os.environ))
    signer.health.write_text(str(int(time.time())))
    interval = int(os.environ.get("INTERVAL", "600"))
    log.info(logfmt(event="start", zot=signer.zot, key=signer.key, auth="client-cert" if signer.registry_auth else "anonymous",
                    interval=interval, dry_run=str(signer.dry).lower(), lists_sha256=signer.lists_hash()[:12]))
    while True:
        signer.cycle()
        if os.environ.get("ONCE") == "1":
            return
        log.debug(logfmt(event="sleep", secs=interval))
        time.sleep(interval)


if __name__ == "__main__":
    main()
