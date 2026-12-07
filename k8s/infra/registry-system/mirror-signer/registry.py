"""What the checker and the signer share: the mirror lists and questions to a registry."""
import hashlib
import logging
import os
import subprocess
import sys
from pathlib import Path

import yaml

# a ref or status from a task file or a registry answer must not start a log line of its own
CONTROL = {c: f"\\x{c:02x}" for c in (*range(32), 127)}


class OneLineFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return super().format(record).translate(CONTROL)


def setup_logging() -> None:
    """LOG_LEVEL=DEBUG also logs every entry that needs nothing."""
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(OneLineFormatter("%(levelname)s %(message)s"))
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper(), handlers=[handler])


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


def split_ref(ref: str) -> tuple[str, str | None]:
    """(repository, digest) of a digest entry, (repository, None) of a tag entry."""
    if "@" in ref:
        repo, digest = ref.split("@")
        return repo, digest
    return ref.rsplit(":", 1)[0], None


def run(cmd: list[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Output as bytes: a manifest is hashed as served. A command that hangs ends as exit code 124, not as an exception."""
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
