"""What the checker asks the signer to sign: one small JSON file per entry in a shared directory.

The checker reads upstream registries and holds no key; the signer holds the key and reads nothing but these files, the lists and zot.
A file is untrusted input for the signer, which signs a task only if its ref is in the lists and zot holds its digest.
"""
import hashlib
import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class Task:
    ref: str  # the list entry, as entries() writes it
    digest: str  # what zot holds for it, and what upstream serves
    upstream_status: str  # annotation of the signature: how the upstream signature was checked
    missing_signature: bool
    missing_provenance: bool

    def __post_init__(self) -> None:
        if not (isinstance(self.missing_signature, bool) and isinstance(self.missing_provenance, bool)):
            raise ValueError("a flag is not a boolean")  # the string "false" would read as true

    @property
    def file_name(self) -> str:
        return hashlib.sha256(f"{self.ref} {self.digest}".encode()).hexdigest()[:32] + ".json"


def write(queue: Path, task: Task) -> bool:
    """False if the same task is already waiting."""
    path = queue / task.file_name
    if path.exists():
        return False
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(asdict(task)))
    os.replace(partial, path)  # the signer never sees half a file
    return True


def pending(queue: Path) -> list[Path]:
    return sorted(queue.glob("*.json"))


def read(path: Path) -> Task:
    try:
        return Task(**json.loads(path.read_text()))
    except (OSError, ValueError, TypeError) as error:
        raise ValueError(f"{path.name}: {error}") from error
