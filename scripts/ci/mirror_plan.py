#!/usr/bin/env python3
"""What the mirror still has to copy: the entries of the mirror lists that zot does not hold yet.

  mirror_plan.py wanted <list>... [--only <ref>]
  mirror_plan.py missing <wanted.json> <mirror.txt> [--force]

`wanted` prints the entries of the lists as JSON, [{"repo", "tag", "stored_tag"}]. An entry is a tag (`1.2.3`) or a digest (`sha256:<hex>`).
`--only` keeps the one entry that a reference names (`registry/path:tag` or `registry/path@sha256:<hex>`) and fails when the lists do not have it.
zot stores the copy of a digest entry under the tag `pin-<first 16 hex>` (stored_tag), which keeps it out of the untagged-manifest retention and
is derived from the digest, so it never names other content; a tag entry is stored under its own tag.

`missing` prints the entries of wanted.json whose stored_tag is not among the tags of mirror.txt (`<repo> <tag>` per line), or all of them with `--force`.
Needs PyYAML.
"""
import argparse
import json
import re
import sys
from pathlib import Path

import yaml

PIN_HEX = 16
REFERENCE = re.compile(r"^(?P<repo>[^@]+?)(?::(?P<tag>[^:/@]+)|@(?P<digest>sha256:[0-9a-f]{64}))$")


def stored_tag(value: str) -> str:
    """The tag that zot keeps the copy of an entry under."""
    return f"pin-{value.removeprefix('sha256:')[:PIN_HEX]}" if value.startswith("sha256:") else value


def entry(repo: str, value: str) -> dict[str, str]:
    return {"repo": repo, "tag": value, "stored_tag": stored_tag(value)}


def wanted(lists: list[Path]) -> list[dict[str, str]]:
    """The entries of the lists, `<registry>: {images: {<repository>: [<entry>]}}`, without duplicates."""
    entries = {}
    for path in lists:
        for registry, section in yaml.safe_load(path.read_text()).items():
            for repository, values in section["images"].items():
                for value in values:
                    entries[(f"{registry}/{repository}", value)] = entry(f"{registry}/{repository}", value)
    return [entries[key] for key in sorted(entries)]


def only(entries: list[dict[str, str]], reference: str) -> list[dict[str, str]]:
    match = REFERENCE.match(reference)
    if not match:
        raise SystemExit(f"::error::{reference} is neither registry/path:tag nor registry/path@sha256:<hex>")
    value = match["digest"] or match["tag"]
    found = [e for e in entries if (e["repo"], e["tag"]) == (match["repo"], value)]
    if not found:
        raise SystemExit(f"::error::{reference} is not an entry of the lists")
    return found


def missing(entries: list[dict[str, str]], mirror: str, force: bool = False) -> list[dict[str, str]]:
    """mirror is `<repo> <tag>` per line, the tags that zot has."""
    have = {tuple(line.split(" ", 1)) for line in mirror.splitlines() if line}
    return [e for e in entries if force or (e["repo"], e["stored_tag"]) not in have]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    cmd = commands.add_parser("wanted")
    cmd.add_argument("lists", nargs="+", type=Path)
    cmd.add_argument("--only")
    cmd = commands.add_parser("missing")
    cmd.add_argument("wanted", type=Path)
    cmd.add_argument("mirror", type=Path)
    cmd.add_argument("--force", action="store_true")
    args = parser.parse_args()

    if args.command == "wanted":
        result = wanted(args.lists)
        if args.only:
            result = only(result, args.only)
    else:
        result = missing(json.loads(args.wanted.read_text()), args.mirror.read_text(), args.force)
    json.dump(result, sys.stdout, separators=(",", ":"))


if __name__ == "__main__":
    main()
