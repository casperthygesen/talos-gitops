#!/usr/bin/env python3
"""Fails when zot lacks an entry of the mirror lists, or holds another digest than the manifests pin.

Usage: check_zot_holds.py <zot host:port> [<k8s dir>]

Reads mirrored-images.yaml, mirrored-images-talos.yaml and mirrored-helmcharts.yaml, asks zot (skopeo) for the manifest of every
<registry>/<path>:<tag> and compares its digest with the tag@digest pins of the manifests (pinned_digests.py). The charts and the images
of Talos have no pin: they only have to exist. Needs skopeo and PyYAML.
"""
import hashlib
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pinned_digests
import yaml

LISTS = ["mirrored-images.yaml", "mirrored-images-talos.yaml", "mirrored-helmcharts.yaml"]


def entries() -> list[str]:
    """host/repository:tag (host/repository@digest for a digest entry) of every list entry."""
    found = {
        f"{host}/{repo}{'@' if str(tag).startswith('sha256:') else ':'}{tag}"
        for file in LISTS
        for host, data in yaml.safe_load(Path(file).read_text()).items()
        for repo, tags in data.get("images", {}).items()
        for tag in tags
    }
    return sorted(found)


def digest(zot: str, entry: str) -> str | None:
    """The digest of the manifest zot serves for the entry, None when zot has none."""
    result = subprocess.run(["skopeo", "inspect", "--raw", f"docker://{zot}/{entry}"], capture_output=True, check=False)
    if result.returncode != 0:
        return None
    return "sha256:" + hashlib.sha256(result.stdout).hexdigest()


def main() -> int:
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    zot = sys.argv[1]
    pins = pinned_digests.pins(sys.argv[2] if len(sys.argv) == 3 else "k8s")
    wanted = entries()
    with ThreadPoolExecutor(max_workers=8) as pool:
        held = list(pool.map(lambda entry: digest(zot, entry), wanted))
    missing = [e for e, d in zip(wanted, held) if d is None]
    different = [(e, d, pins[e]) for e, d in zip(wanted, held) if d is not None and e in pins and d not in pins[e]]
    for entry in missing:
        print(f"::error::not in zot: {entry}")
    for entry, got, pinned in different:
        print(f"::error::zot holds {got} for {entry}, the manifests pin {', '.join(sorted(pinned))}")
    print(f"{len(wanted)} entries, {len(missing)} missing, {len(different)} with another digest")
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        lines = [f"## {'❌' if missing or different else '✅'} zot holds the mirror lists", "", f"{len(wanted)} entries: {len(missing)} missing, {len(different)} with another digest than the manifests pin."]
        lines += [f"- missing: `{e}`" for e in missing] + [f"- other digest: `{e}`" for e, _, _ in different]
        with open(path, "a") as f:
            f.write("\n".join(lines) + "\n")
    return 1 if missing or different else 0


if __name__ == "__main__":
    sys.exit(main())
