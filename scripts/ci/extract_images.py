#!/usr/bin/env python3
"""Prints the container images that one manifest adds or re-tags compared with its old version.

Usage: extract_images.py <old-file> <new-file> [<name>]

Both files are read as Kubernetes YAML with the Flux variables already resolved (`flux envsubst`); the old one may be empty
(a new file). A `.conf` file (a Quadlet drop-in such as runner-site.conf) is no YAML: only its `Image=` values count. An image of the new file that the old file lacks is reported with `oldref`, the image of the same repository it
replaced ("" if none). Prints a JSON array of {file, oldref, ref}, [] when no image changed; `file` is <name>, by default
<new-file>. Needs PyYAML.
"""
import argparse
import json
import re
import sys
from pathlib import Path

import yaml


class Loader(yaml.SafeLoader):
    """SafeLoader that tolerates a bare `=` scalar, which appears in rendered CRDs."""


Loader.add_constructor("tag:yaml.org,2002:value", lambda loader, node: node.value)


def images_in(content, mappings=False):
    """All image references in a manifest: `image:` fields and env vars named *_IMAGE, at any depth.

    With `mappings`, an `image: {repository, tag}` mapping counts too. The mirror list checks do not use it: they would then
    require a digest entry for every such pin, which the lists keep as tag entries."""
    refs = []

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for key, value in node.items():
                if key == "image" and isinstance(value, str):
                    refs.append(value)
                elif mappings and key == "image" and isinstance(value, dict) and isinstance(value.get("repository"), str) and value.get("tag"):
                    # the operator and chart form: image: {repository: ..., tag: v1@sha256:...}
                    refs.append(f"{value['repository']}:{value['tag']}")
                elif key == "imageName" and isinstance(value, str):
                    refs.append(value)
                elif key == "env" and isinstance(value, list):
                    for var in value:
                        if isinstance(var, dict) and str(var.get("name")).endswith("_IMAGE"):
                            refs.append(var.get("value"))
                else:
                    walk(value)

    try:
        for doc in yaml.load_all(content, Loader=Loader):
            walk(doc)
    except yaml.YAMLError as e:
        print(f"::warning::cannot parse YAML: {e}", file=sys.stderr)

    refs = [r.strip() for r in refs if isinstance(r, str)]
    # Only registry references: skip bare names such as "traefik" and values with unresolved variables.
    return [r for r in dict.fromkeys(refs) if "/" in r and "${" not in r and " " not in r]


# a reference that names its digest, anywhere in a text (oci:// URLs are charts, not images: the lookbehind skips them)
PINNED = re.compile(r"(?<![\w./:@-])[a-z0-9][a-z0-9.-]*(?::\d+)?/[a-z0-9._/-]+(?::[\w.-]+)?@sha256:[a-f0-9]{64}")


def pinned_images(content):
    """The references of a manifest that name a digest: the ones images_in finds, and those inside a string (a kustomize patch)."""
    return list(dict.fromkeys([r for r in images_in(content) if "@" in r] + PINNED.findall(content)))


def conf_images(content):
    """The `Image=` values of a Quadlet .conf file, which is no YAML."""
    values = (line.partition("=") for line in content.splitlines())
    return list(dict.fromkeys(value.strip() for key, _, value in values if key == "Image"))


def all_images(content):
    """images_in plus the pinned references that it does not find, so a change of an embedded pin counts as a changed image."""
    return list(dict.fromkeys(images_in(content, mappings=True) + pinned_images(content)))


# the zot of the LAN: a reference that reads from it by address names the upstream image behind the prefix
ZOT_PREFIX = "192.168.1.240:5000/"


def upstream(ref):
    """The reference without the zot address: 192.168.1.240:5000/ghcr.io/a/b:1@sha256:... -> ghcr.io/a/b:1@sha256:..."""
    return ref.removeprefix(ZOT_PREFIX)


def repository(ref):
    """registry:5000/name:tag@sha256:... -> registry:5000/name"""
    path, _, name = ref.split("@")[0].rpartition("/")
    return f"{path}/{name.split(':')[0]}"


def mirror_key(ref):
    """The tag form of a reference: registry/repository:tag, or registry/repository@digest when there is no tag."""
    name, _, digest = ref.partition("@")
    first, slash, _ = name.partition("/")
    if not (slash and ("." in first or ":" in first or first == "localhost")):  # no registry: Docker Hub
        name = "docker.io/" + (name if "/" in name else "library/" + name)
    has_tag = ":" in name.rpartition("/")[2]
    return name if has_tag else f"{name}@{digest}"


def digest_key(ref):
    """registry/repository@digest of a reference that has a digest, else its mirror_key."""
    key = mirror_key(ref)
    digest = ref.partition("@")[2]
    if not digest:
        return key
    base = key.partition("@")[0]
    if ":" in base.rpartition("/")[2]:
        base = base.rpartition(":")[0]
    return f"{base}@{digest}"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("old")
    parser.add_argument("new")
    parser.add_argument("name", nargs="?")
    args = parser.parse_args()

    find = conf_images if (args.name or args.new).endswith(".conf") else all_images
    old = find(Path(args.old).read_text())
    new = find(Path(args.new).read_text())
    old_by_repo = {repository(ref): ref for ref in old}
    print(
        json.dumps(
            [
                {"file": args.name or args.new, "oldref": old_by_repo.get(repository(ref), ""), "ref": ref}
                for ref in new
                if ref not in old
            ]
        )
    )


if __name__ == "__main__":
    main()
