#!/usr/bin/env python3
"""Rewrite the tag entries of .github/mirror/mirrored-images.yaml that a manifest under k8s/ pins as tag@digest into digest entries.

  migrate-mirror-digests.py [<list>]

`- "v1.2.3"` becomes `- "sha256:<hex>" # v1.2.3`, the digest being the one the manifests pin (scripts/ci/pinned_digests.py). An entry that no
manifest pins stays as it is and is reported, as is one that the manifests pin at several digests. Needs PyYAML.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script directory out
import mirror_list  # noqa: E402
import pinned_digests  # noqa: E402


def main() -> None:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else ".github/mirror/mirrored-images.yaml")
    pins = pinned_digests.pins()
    lines = path.read_text().splitlines()
    converted = 0
    for i, repo, value in list(mirror_list.entries(lines)):
        if value.startswith("sha256:"):
            continue
        digests = pins.get(f"{repo}:{value}", set())
        if len(digests) == 1:
            lines[i] = mirror_list.digest_entry(next(iter(digests)), value)
            converted += 1
        else:
            print(f"kept {repo}:{value}: " + ("no manifest pins it" if not digests else f"pinned at {len(digests)} digests: {', '.join(sorted(digests))}"))
    path.write_text("\n".join(lines) + "\n")
    print(f"{converted} entries rewritten")


if __name__ == "__main__":
    main()
