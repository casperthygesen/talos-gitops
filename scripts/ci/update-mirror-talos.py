#!/usr/bin/env python3
"""Rewrite the "# Talos" entries of mirrored-images.yaml for the KUBERNETES_VERSION in talos.env.

The images Talos pulls are the output of `talosctl images k8s-bundle --k8s-version=$KUBERNETES_VERSION` (talosctl from mise.toml), the
same list scripts/ci/check-mirror-lists.py requires. Entries under a "# Talos" comment are replaced by that list; every other entry and
comment stays as it is. A Talos image that a "# renovate:" entry lists already is not added a second time. Nothing changes when the list
is up to date, so the output is stable.

  update-mirror-talos.py          rewrite mirrored-images.yaml in place

Needs PyYAML and talosctl (it reuses check-mirror-lists.py).
"""
import importlib.util
import re
import sys
from pathlib import Path

LIST = Path("mirrored-images.yaml")
TALOS = "# Talos"

_spec = importlib.util.spec_from_file_location("check_mirror_lists", Path(__file__).with_name("check-mirror-lists.py"))
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

REGISTRY = re.compile(r"^(\S+):$")
IMAGES = re.compile(r"^  images:$")
REPO = re.compile(r"^    (\S+):$")
COMMENT = re.compile(r"^      (# .*)$")
TAG = re.compile(r'^      - "(.*)"$')


def parse(text: str) -> tuple[list[str], dict[str, dict[str, list[tuple[str, str]]]]]:
    """The header (everything before the first registry) and registry -> repository -> [(comment, tag)]."""
    header: list[str] = []
    registries: dict[str, dict[str, list[tuple[str, str]]]] = {}
    registry = repo = comment = None
    for number, line in enumerate(text.splitlines(), 1):
        if m := REGISTRY.match(line):
            registry = m[1]
            registries[registry] = {}
        elif registry is None:
            header.append(line)
        elif IMAGES.match(line):
            continue
        elif m := REPO.match(line):
            repo, comment = m[1], ""
            registries[registry][repo] = []
        elif m := COMMENT.match(line):
            comment = m[1]
        elif m := TAG.match(line):
            registries[registry][repo].append((comment, m[1]))
            comment = ""
        else:
            sys.exit(f"{LIST}:{number}: cannot parse {line!r}")
    return header, registries


def render(header: list[str], registries: dict[str, dict[str, list[tuple[str, str]]]]) -> str:
    lines = list(header)
    for registry in registries:
        lines += [f"{registry}:", "  images:"]
        for repo in registries[registry]:
            lines.append(f"    {repo}:")
            for comment, tag in registries[registry][repo]:
                if comment:
                    lines.append(f"      {comment}")
                lines.append(f'      - "{tag}"')
    return "\n".join(lines) + "\n"


def get_or_add(mapping: dict, key: str, default):
    """mapping[key]; a new key goes before the first greater one, so the order of the existing keys is kept as it is."""
    if key not in mapping:
        items = list(mapping.items())
        at = next((i for i, (k, _) in enumerate(items) if k > key), len(items))
        mapping.clear()
        mapping.update(items[:at] + [(key, default)] + items[at:])
    return mapping[key]


def main() -> int:
    header, registries = parse(LIST.read_text())
    # every Talos entry goes, the current list comes back
    for repos in registries.values():
        for repo in list(repos):
            repos[repo] = [(c, t) for c, t in repos[repo] if c != TALOS]
    for ref in sorted(check.key(r) for r in check.talos_images()):
        name, _, tag = ref.rpartition(":")
        registry, _, repo = name.partition("/")
        tags = get_or_add(get_or_add(registries, registry, {}), repo, [])
        if tag not in (t for _, t in tags):
            tags.insert(sum(1 for c, _ in tags if c == TALOS), (TALOS, tag))
    for repos in registries.values():  # a repository that only had Talos tags and has none now
        for repo in [r for r, tags in repos.items() if not tags]:
            del repos[repo]
    registries = {r: repos for r, repos in registries.items() if repos}
    LIST.write_text(render(header, registries))
    return 0


if __name__ == "__main__":
    sys.exit(main())
