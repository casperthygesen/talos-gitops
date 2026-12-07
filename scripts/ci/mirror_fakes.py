"""Shared by test_mirror_checker.py and test_mirror_signer.py: the mirror code with its sibling modules importable, and a fake for registry.run."""
import hashlib
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "k8s/infra/registry-system/mirror-signer"))

IMAGES = """\
ghcr.io:
  images:
    a/b:
      - "1.0"
      - "sha256:abc"
"""
ZOT_MANIFEST, UP_MANIFEST = b"zot manifest", b"upstream manifest"


def digest(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def fake_run(calls, answers):
    """answers: command prefix -> (exit code, stdout bytes); the first prefix that matches wins."""
    def run(cmd, env=None):
        calls.append(cmd)
        for prefix, (code, out) in answers.items():
            if " ".join(cmd).startswith(prefix):
                return mock.Mock(returncode=code, stdout=out, stderr=out)
        return mock.Mock(returncode=1, stdout=b"", stderr=b"")
    return run


def write_lists(directory: Path, images: str = IMAGES) -> None:
    from registry import LIST_FILES
    for name in LIST_FILES:
        (directory / name).write_text(images if name == "mirrored-images.yaml" else "{}\n")
    (directory / "mirror-verify.yaml").write_text("rules: []\n")
