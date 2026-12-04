#!/usr/bin/env python3
"""Set the tags of mirrored-images.yaml that follow a rendered chart to the tags in k8s/**/rendered/.

An entry marked `# rendered: <depName>` instead of `# renovate: ...` has its tag taken from the image `<depName>:<tag>@<digest>`
that the rendered manifests use, so a chart bump and its mirror entry move in the same commit (the render commit).

Usage: sync-mirror-from-rendered.py [mirrored-images.yaml]   rewrites the file in place; exits 1 if an entry has no image or several tags.
"""
import re
import sys
from pathlib import Path

import extract_images as extract

MARKER = re.compile(r'^(?P<comment>\s*# rendered: (?P<dep>\S+)\n)(?P<pre>\s*- ")(?P<tag>[^"]+)(?P<post>")', re.MULTILINE)


def rendered_tags() -> dict[str, set[str]]:
    """repository -> tags of every image reference in the rendered manifests (a chart's documented defaults are skipped)."""
    tags: dict[str, set[str]] = {}
    for path in Path("k8s").rglob("rendered/**/*.y*ml"):
        if path.name == "helm-default-values.yaml":
            continue
        for ref in extract.images_in(path.read_text()):
            name = ref.split("@")[0]
            if ":" in name.rpartition("/")[2]:
                tags.setdefault(extract.repository(ref), set()).add(name.rpartition(":")[2])
    return tags


def main() -> int:
    file = Path(sys.argv[1] if len(sys.argv) > 1 else "mirrored-images.yaml")
    tags = rendered_tags()
    errors: list[str] = []

    def replace(match: re.Match) -> str:
        found = tags.get(match["dep"], set())
        if len(found) != 1:
            errors.append(f"{match['dep']}: expected one tag in k8s/**/rendered/, found {sorted(found) or 'none'}")
            return match[0]
        return f"{match['comment']}{match['pre']}{next(iter(found))}{match['post']}"

    text = file.read_text()
    new = MARKER.sub(replace, text)
    for error in errors:
        print(f"::error::{error}")
    if new != text:
        file.write_text(new)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
