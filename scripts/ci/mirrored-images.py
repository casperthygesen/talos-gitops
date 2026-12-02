#!/usr/bin/env python3
"""Print the skopeo sync YAML (--src yaml) of the third-party images that k8s/ and images/ pin by digest."""
from collections import defaultdict
from pathlib import Path
import re
import sys

HOSTS = ("mirror.gcr.io", "quay.io", "ghcr.io", "registry.k8s.io")
OWN = "ghcr.io/casperthygesen/"
REF = re.compile(
    r"(?<![\w./-])(?P<host>" + "|".join(re.escape(h) for h in HOSTS) + r")/(?P<path>[A-Za-z0-9._/-]+?)(?::[A-Za-z0-9._-]+)?@(?P<digest>sha256:[0-9a-f]{64})"
)


def main() -> int:
    found: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for root in ("k8s", "images"):
        for path in sorted(Path(root).rglob("*")):
            if not path.is_file() or path.stat().st_size > 5_000_000:
                continue
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            for m in REF.finditer(text):
                if f"{m['host']}/{m['path']}".startswith(OWN):
                    continue
                found[m["host"]][m["path"]].add(m["digest"])
    for host in sorted(found):
        print(f"{host}:\n  images:")
        for image in sorted(found[host]):
            print(f"    {image}:")
            for digest in sorted(found[host][image]):
                print(f'      - "{digest}"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
