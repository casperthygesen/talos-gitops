#!/usr/bin/env python3
"""Keep mirrored-images.yaml (the skopeo sync source) in step with the third-party images that k8s/ and images/ pin.

  mirrored-images.py check       fail if a pinned image or a Talos image is not listed, or a listed one is none of: pinned, a Talos
                                 image, marked "# extra"
  mirrored-images.py refs        print the mirror reference of every listed image
  mirrored-images.py digests     print every pinned digest
  mirrored-images.py generate    print a mirrored-images.yaml for the current pins and Talos images (to adopt new images)

The Talos images are `talosctl images k8s-bundle --k8s-version=$KUBERNETES_VERSION` (talos.env; the talosctl version is in
mise.toml). Nodes pull them by tag, so they are listed by tag and have no pin in k8s/.

The yaml is a fixed shape (registry, images, repository, one tag per line), read here without a YAML library.
"""
from collections import defaultdict
from pathlib import Path
import os
import re
import subprocess
import sys

HOSTS = ("mirror.gcr.io", "quay.io", "ghcr.io", "registry.k8s.io")
OWN = "ghcr.io/casperthygesen/"
LIST = Path("mirrored-images.yaml")
MIRROR = "ghcr.io/casperthygesen/mirror"
TALOS_ENV = Path("talos.env")
REF = re.compile(
    r"(?<![\w./-])(?P<host>" + "|".join(re.escape(h) for h in HOSTS) + r")/(?P<path>[A-Za-z0-9._/-]+?)(?::(?P<tag>[A-Za-z0-9._-]+))?@(?P<digest>sha256:[0-9a-f]{64})"
)
BUNDLE_REF = re.compile(r"^(?P<host>[a-z0-9.-]+)/(?P<path>[A-Za-z0-9._/-]+):(?P<tag>[A-Za-z0-9._-]+)$")
HOST_LINE = re.compile(r"^([a-z0-9.-]+):\s*$")
REPO_LINE = re.compile(r"^    ([A-Za-z0-9._/-]+):\s*$")
ENTRY_LINE = re.compile(r'^      - "?([A-Za-z0-9._:-]+)"?\s*(#\s*extra\b.*)?$')


def pinned() -> defaultdict[tuple[str, str], dict[str, set[str]]]:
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


def talos_images() -> set[tuple[str, str, str]]:
    """(host, path, tag) of the images Talos pulls for the Kubernetes version in talos.env."""
    version = re.search(r"^KUBERNETES_VERSION=(\S+)", TALOS_ENV.read_text(), re.M)
    if not version:
        sys.exit(f"{TALOS_ENV}: no KUBERNETES_VERSION")
    out = subprocess.run(
        ["talosctl", "images", "k8s-bundle", f"--k8s-version={version[1]}"], check=True, capture_output=True, text=True, env=os.environ
    ).stdout
    images = set()
    for line in out.split():
        m = BUNDLE_REF.match(line)
        if not m or m["host"] not in HOSTS:
            sys.exit(f"talosctl image not mirrorable (unknown registry or no tag): {line}")
        images.add((m["host"], m["path"], m["tag"]))
    return images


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
    talos = talos_images()
    problems = []
    for host, path, tag in sorted(talos):
        if tag not in entries.get((host, path), set()):
            problems.append(f"Talos image not in {LIST}: {host}/{path}  {tag}")
    for key, tags in sorted(pins.items()):
        for tag in sorted(tags):
            if tag not in entries.get(key, set()):
                problems.append(f"pinned but not in {LIST}: {key[0]}/{key[1]}  {tag}")
    for key, tags in sorted(entries.items()):
        for tag in sorted(tags):
            if tag not in pins.get(key, {}) and (*key, tag) not in talos and (*key, tag) not in extra:
                problems.append(f"in {LIST} but neither pinned nor a Talos image (remove it, or mark it '# extra'): {key[0]}/{key[1]}  {tag}")
    for problem in problems:
        print(f"::error::{problem}")
    print(f"{sum(len(t) for t in pins.values())} pinned entries, {sum(len(t) for t in entries.values())} listed, {len(problems)} problems")
    return 1 if problems else 0


def refs() -> int:
    for (host, path), tags in sorted(listed()[0].items()):
        for tag in sorted(tags):
            print(f"{MIRROR}/{host}/{path}" + (f"@{tag}" if tag.startswith("sha256:") else f":{tag}"))
    return 0


def digests() -> int:
    for tags in pinned().values():
        for found in tags.values():
            for digest in sorted(found):
                print(digest)
    return 0


def generate() -> int:
    pins = pinned()
    by_host: dict[str, dict[str, set[str]]] = defaultdict(dict)
    for (host, path), tags in pins.items():
        by_host[host][path] = set(tags)
    talos = talos_images()
    for host, path, tag in talos:
        by_host[host].setdefault(path, set()).add(tag)
    for host in sorted(by_host):
        print(f"{host}:\n  images:")
        for path in sorted(by_host[host]):
            print(f"    {path}:")
            for tag in sorted(by_host[host][path]):
                if (host, path, tag) in talos and tag not in pins[(host, path)]:
                    print("      # Talos image for KUBERNETES_VERSION in talos.env, not Renovate's")
                elif not tag.startswith("sha256:"):
                    print(f"      # renovate: datasource=docker depName={host}/{path}")
                print(f'      - "{tag}"')
    return 0


if __name__ == "__main__":
    modes = {"check": check, "refs": refs, "digests": digests, "generate": generate}
    if len(sys.argv) != 2 or sys.argv[1] not in modes:
        sys.exit(__doc__)
    sys.exit(modes[sys.argv[1]]())
