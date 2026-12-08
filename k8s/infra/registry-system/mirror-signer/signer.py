#!/usr/bin/env python3
"""Signs the mirror copies in zot that the mirror lists name.

Entries whose copy in zot has no signature or no provenance, as an OCI referrer (cosign 3 bundles) or a sha256-<hex>.sig or .att tag
(older cosign), go first, so a new copy does not wait for the cosign checks of all the others; every entry is still checked. Within
each of the two groups, one worker per registry goes through its entries one after the other. A copy in zot that carries the signature
and the provenance of our key is done. Otherwise zot must hold the digest upstream serves, the upstream signature is checked as mirror-verify.yaml says
(upstream_verify.py), and what is missing is signed and attested.
It reads manifests and signatures, never image content. One run is one pass; it exits 1 if a command failed. DRY_RUN=1 signs nothing.

Every line is "<UTC timestamp> [<LEVEL>] [signer] event=... key=value ...", and every level is printed:
  DEBUG  the copy is already signed
  INFO   something was signed, or the run started or ended
  WARN   the copy is not in zot, or it was refused (digest differs, upstream signature not verified)
  ERROR  a command failed

Environment: ZOT (host:port), ZOT_CA, LISTS_DIR, COSIGN_KEY, COSIGN_PUB, COSIGN_PASSWORD, ZOT_CLIENT_CERT, ZOT_CLIENT_KEY, SIGNER_ID, DRY_RUN.
"""
import hashlib
import json
import logging
import os
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

log = logging.getLogger("signer")

LIST_FILES = ["mirrored-images.yaml", "mirrored-images-talos.yaml", "mirrored-helmcharts.yaml"]
# dev.sigstore.bundle.predicateType of the bundles cosign 3 writes as OCI referrers
SIGNATURE_TYPE, PROVENANCE_TYPE = "https://sigstore.dev/cosign/sign/v1", "https://slsa.dev/provenance/v1"
# Our own key needs no Sigstore service: verify without the transparency log, as Talos does for a publicKey rule, and sign with a
# signing config that names no service. Without them cosign refreshes TUF on every call and uploads to Rekor; upstream checks still go online.
OFFLINE_VERIFY = ["--insecure-ignore-tlog"]
OFFLINE_SIGNING_CONFIG = '{"mediaType": "application/vnd.dev.sigstore.signingconfig.v0.2+json", "rekorTlogConfig": {}, "tsaConfig": {}}'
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


def repo_of(ref: str) -> str:
    return ref.split("@")[0] if "@" in ref else ref.rsplit(":", 1)[0]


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
    """The digest a registry serves for the reference: the hash of its manifest (skopeo --raw returns it unchanged).

    None if the registry has no such image; any other failure (timeout, TLS, an unreachable registry) raises, so it counts as an error.
    """
    result = run(["skopeo", "inspect", "--raw", f"docker://{ref}"])
    if result.returncode == 0 and result.stdout:
        return f"sha256:{hashlib.sha256(result.stdout).hexdigest()}"
    error = last_line(result)
    if any(text in error.lower() for text in ("manifest unknown", "name unknown", "not known to registry")):
        return None
    raise RuntimeError(f"skopeo inspect {ref}: {error}")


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
        self.tls = ssl.create_default_context(cafile=env.get("ZOT_CA", "/etc/zot-ca/ca.crt"))
        if cert and key:
            self.tls.load_cert_chain(cert, key)
        self.dry = env.get("DRY_RUN") == "1"
        signing_config = Path(tempfile.mkdtemp()) / "signing-config.json"
        signing_config.write_text(OFFLINE_SIGNING_CONFIG)
        self.offline_signing = ["--signing-config", str(signing_config)]

    def check(self, ref: str) -> tuple[str, dict[str, str]]:
        """(status, the fields of its log line) of one entry; signs what is missing."""
        repo = repo_of(ref)
        mirrored = digest_of(f"{self.zot}/{ref}")
        if mirrored is None:
            return "not_in_zot", {}
        target = f"{self.zot}/{repo}@{mirrored}"
        missing = [name for name, cmd in (("signature", ["cosign", "verify", "--key", self.pub, *OFFLINE_VERIFY, target]),
                                          ("provenance", ["cosign", "verify-attestation", "--key", self.pub, *OFFLINE_VERIFY,
                                                          "--type", "slsaprovenance1", target]))
                   if run(cmd).returncode != 0]
        if not missing:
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
            result = run(["cosign", "sign", "--yes", "--key", self.key, *self.offline_signing, *self.registry_auth, *flags, target],
                         self.cosign_env)
            if result.returncode != 0:
                return "error", {**fields, "reason": f"cosign sign: {last_line(result)}"}
        if "provenance" in missing:
            with tempfile.NamedTemporaryFile("w", suffix=".json") as predicate:
                json.dump(provenance(ref, mirrored, self.signer_id, self.lists_hash()), predicate)
                predicate.flush()
                result = run(["cosign", "attest", "--yes", "--key", self.key, *self.offline_signing, *self.registry_auth,
                              "--type", "slsaprovenance1", "--predicate", predicate.name, target], self.cosign_env)
            if result.returncode != 0:
                return "error", {**fields, "reason": f"cosign attest: {last_line(result)}"}
        return "wrote", fields

    def lists_hash(self) -> str:
        return hashlib.sha256(b"".join((self.lists / name).read_bytes() for name in LIST_FILES)).hexdigest()

    def looks_signed(self, ref: str, tags: set[str]) -> bool:
        """A signature and a provenance as bundle referrers (cosign 3) or as .sig and .att tags (older cosign).

        Only orders the entries: what is there can still fail to verify.
        """
        try:
            digest = digest_of(f"{self.zot}/{ref}")
            if digest is None:
                return False
            url = f"https://{self.zot}/v2/{repo_of(ref)}/referrers/{digest}"
            with urllib.request.urlopen(url, context=self.tls, timeout=60) as response:
                index = json.load(response)
        except Exception:  # an entry that cannot be triaged goes first
            return False
        types = {(m.get("annotations") or {}).get("dev.sigstore.bundle.predicateType") for m in index.get("manifests") or []}
        legacy = digest.replace(":", "-")
        return ((SIGNATURE_TYPE in types or f"{legacy}.sig" in tags) and (PROVENANCE_TYPE in types or f"{legacy}.att" in tags))

    def tags(self, repo: str) -> set[str]:
        """Empty if zot cannot list them: its entries then go first, which costs nothing but order."""
        result = run(["skopeo", "list-tags", f"docker://{self.zot}/{repo}"])
        return set(json.loads(result.stdout).get("Tags") or []) if result.returncode == 0 else set()

    def run(self) -> Counter:
        refs, start = entries(self.lists), time.monotonic()
        repos = list(dict.fromkeys(map(repo_of, refs)))
        # zot only: tags, manifests and referrers, no cosign and no upstream
        with ThreadPoolExecutor(4) as pool:  # four tools at a time fit the memory limit
            tags = dict(zip(repos, pool.map(self.tags, repos)))
            signed = list(pool.map(lambda ref: self.looks_signed(ref, tags[repo_of(ref)]), refs))
        first = [ref for ref, ok in zip(refs, signed) if not ok]
        rest = [ref for ref, ok in zip(refs, signed) if ok]
        log.info(logfmt(event="run_start", entries=len(refs), registries=len({ref.partition("/")[0] for ref in refs}),
                        unsigned_first=len(first), triage_secs=round(time.monotonic() - start)))
        counts = Counter()
        for group in (first, rest):
            counts.update(self.run_group(group))
        log.info(logfmt(event="run_done", secs=round(time.monotonic() - start), **counts))
        return counts

    def run_group(self, refs: list[str]) -> Counter:
        """One worker per registry, so a slow registry does not hold up the others; each goes through its entries one after the other."""
        by_registry: dict[str, list[str]] = {}
        for ref in refs:
            by_registry.setdefault(ref.partition("/")[0], []).append(ref)
        counts = Counter()
        with ThreadPoolExecutor(max(1, len(by_registry))) as pool:
            for part in pool.map(self.run_registry, by_registry.values()):
                counts.update(part)
        return counts

    def run_registry(self, refs: list[str]) -> Counter:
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
        return counts


def main() -> None:
    logging.addLevelName(logging.WARNING, "WARN")
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] [%(name)s] %(message)s", "%Y-%m-%dT%H:%M:%SZ"))
    handler.formatter.converter = time.gmtime
    logging.basicConfig(level=logging.DEBUG, handlers=[handler])  # nothing is filtered
    signer = Signer(dict(os.environ))
    log.info(logfmt(event="start", zot=signer.zot, key=signer.key, auth="client-cert" if signer.registry_auth else "anonymous",
                    dry_run=str(signer.dry).lower(), lists_sha256=signer.lists_hash()[:12]))
    counts = signer.run()
    sys.exit(1 if counts["error"] else 0)  # the Job shows as failed; refusals and missing copies are warnings


if __name__ == "__main__":
    main()
