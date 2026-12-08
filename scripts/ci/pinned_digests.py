#!/usr/bin/env python3
"""Prints the digests that the manifests under k8s/ pin for one mirror list entry.

Usage: pinned_digests.py <registry/repository:tag> [<dir>]
       pinned_digests.py --all [<dir>]      every "<entry> <digest>" pair, one per line

The entry is written as in .github/mirror/mirrored-images.yaml. Every manifest that names the image as tag@digest (extract_images.py) contributes its
digest; one per line, sorted, nothing when no manifest pins the entry (the images of Talos, charts). Needs PyYAML.
"""
import sys
from pathlib import Path

import extract_images as extract


def pins(root: str = "k8s") -> dict[str, set[str]]:
    """{mirror key: digests} of every tag@digest reference in the manifests under root."""
    found: dict[str, set[str]] = {}
    for path in Path(root).rglob("*.y*ml"):
        if path.name == "helm-default-values.yaml":  # a chart's documented defaults, never deployed
            continue
        for ref in extract.images_in(path.read_text()):
            digest = ref.partition("@")[2]
            if digest:
                found.setdefault(extract.mirror_key(ref), set()).add(digest)
    return found


def main() -> int:
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    found = pins(sys.argv[2] if len(sys.argv) == 3 else "k8s")
    if sys.argv[1] == "--all":
        for entry, digests in sorted(found.items()):
            for digest in sorted(digests):
                print(entry, digest)
        return 0
    for digest in sorted(found.get(sys.argv[1], ())):
        print(digest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
