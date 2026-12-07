"""What the checker and the signer share: the mirror lists and questions to a registry."""
import hashlib
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import yaml

def setup_logging() -> None:
    """Every level is logged, debug included: the level=... field says what needs attention, nothing is filtered."""
    for level in (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR):
        logging.addLevelName(level, logging.getLevelName(level).lower())
    logging.basicConfig(stream=sys.stdout, level=logging.DEBUG, format="level=%(levelname)s %(message)s")


def logfmt(**fields: object) -> str:
    """One log line of key=value pairs, e.g. `event=image reg=ghcr.io image=a/b:1.0 status=signed`; None values are left out.

    A value with a space, a quote, an = or a control character is quoted, so a value from a task file or a registry stays in its field.
    """
    def value(v: object) -> str:
        text = str(v)
        return json.dumps(text) if not text or any(c in ' "=' or not c.isprintable() for c in text) else text
    return " ".join(f"{key}={value(v)}" for key, v in fields.items() if v is not None)


def split_registry(ref: str) -> dict[str, str]:
    """{"reg": "ghcr.io", "image": "a/b:1.0"} of a list entry."""
    reg, image = ref.split("/", 1)
    return {"reg": reg, "image": image}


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
