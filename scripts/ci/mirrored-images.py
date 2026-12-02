#!/usr/bin/env python3
"""Keep mirrored-images.yaml (the skopeo sync source) in step with the third-party images that k8s/ and images/ pin.

  mirrored-images.py check       fail if a pinned image is not listed, or a listed one is neither pinned nor marked "# extra"
  mirrored-images.py pins        print "<upstream ref> <mirror ref> <digest>" for every pin (both must serve exactly that digest)
  mirrored-images.py generate    print a mirrored-images.yaml for the current pins (to adopt new images; add the renovate comments by hand)

The yaml is a fixed shape (registry, images, repository, one tag per line), read here without a YAML library.
"""
from collections import defaultdict
from pathlib import Path
import re
import sys

HOSTS = ("mirror.gcr.io", "quay.io", "ghcr.io", "registry.k8s.io")
OWN = "ghcr.io/casperthygesen/"
LIST = Path("mirrored-images.yaml")
MIRROR = "ghcr.io/casperthygesen/mirror"
REF = re.compile(
    r"(?<![\w./-])(?P<host>" + "|".join(re.escape(h) for h in HOSTS) + r")/(?P<path>[A-Za-z0-9._/-]+?)(?::(?P<tag>[A-Za-z0-9._-]+))?@(?P<digest>sha256:[0-9a-f]{64})"
)
HOST_LINE = re.compile(r"^([a-z0-9.-]+):\s*$")
REPO_LINE = re.compile(r"^    ([A-Za-z0-9._/-]+):\s*$")
ENTRY_LINE = re.compile(r'^      - "?([A-Za-z0-9._:-]+)"?\s*(#\s*extra\b.*)?$')


def pinned() -> dict[tuple[str, str], dict[str, set[str]]]:
    """(host, path) -> entry (tag, or the digest when the pin has no tag) -> digests pinned under it."""
    found: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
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
                found[(m["host"], m["path"])][m["tag"] or m["digest"]].add(m["digest"])
    return found


def listed() -> tuple[dict[tuple[str, str], set[str]], set[tuple[str, str, str]]]:
    """The entries of mirrored-images.yaml, and those marked "# extra"."""
    entries: dict[tuple[str, str], set[str]] = defaultdict(set)
    extra: set[tuple[str, str, str]] = set()
    host = repo = None
    for n, line in enumerate(LIST.read_text().splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#") or line == "---":
            continue
        if m := HOST_LINE.match(line):
            host, repo = m[1], None
        elif line == "  images:":
            continue
        elif m := REPO_LINE.match(line):
            repo = m[1]
        elif m := ENTRY_LINE.match(line):
            if not (host and repo):
                sys.exit(f"{LIST}:{n}: entry outside a repository")
            entries[(host, repo)].add(m[1])
            if m[2]:
                extra.add((host, repo, m[1]))
        else:
            sys.exit(f"{LIST}:{n}: unexpected line: {line}")
    return entries, extra


def check() -> int:
    pins = pinned()
    entries, extra = listed()
    problems = []
    for key, tags in sorted(pins.items()):
        for tag in sorted(tags):
            if tag not in entries.get(key, set()):
                problems.append(f"pinned but not in {LIST}: {key[0]}/{key[1]}  {tag}")
    for key, tags in sorted(entries.items()):
        for tag in sorted(tags):
            if tag not in pins.get(key, {}) and (*key, tag) not in extra:
                problems.append(f"in {LIST} but not pinned (remove it, or mark it '# extra'): {key[0]}/{key[1]}  {tag}")
    for problem in problems:
        print(f"::error::{problem}")
    print(f"{sum(len(t) for t in pins.values())} pinned entries, {sum(len(t) for t in entries.values())} listed, {len(problems)} problems")
    return 1 if problems else 0


def pins_out() -> int:
    for (host, path), tags in sorted(pinned().items()):
        for tag, digests in sorted(tags.items()):
            # a tag can be pinned at two digests (a stale pin somewhere): the mirror serves one, so report both
            for digest in sorted(digests):
                suffix = f"@{tag}" if tag.startswith("sha256:") else f":{tag}"
                print(f"{host}/{path}{suffix} {MIRROR}/{host}/{path}{suffix} {digest}")
    return 0


def generate() -> int:
    by_host: dict[str, dict[str, set[str]]] = defaultdict(dict)
    for (host, path), tags in pinned().items():
        by_host[host][path] = set(tags)
    for host in sorted(by_host):
        print(f"{host}:\n  images:")
        for path in sorted(by_host[host]):
            print(f"    {path}:")
            for tag in sorted(by_host[host][path]):
                if not tag.startswith("sha256:"):
                    print(f"      # renovate: datasource=docker depName={host}/{path}")
                print(f'      - "{tag}"')
    return 0


if __name__ == "__main__":
    modes = {"check": check, "pins": pins_out, "generate": generate}
    if len(sys.argv) != 2 or sys.argv[1] not in modes:
        sys.exit(__doc__)
    sys.exit(modes[sys.argv[1]]())
