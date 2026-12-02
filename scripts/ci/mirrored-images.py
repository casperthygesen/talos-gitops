#!/usr/bin/env python3
"""Fail if an image that k8s/ uses, or that Talos pulls, is not in mirrored-images.yaml.

The images are the references in the manifests under k8s/ (scripts/ci/extract-images.py) and the output of
`talosctl images k8s-bundle --k8s-version=$KUBERNETES_VERSION` (talos.env). Needs PyYAML and talosctl.
"""
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import yaml

OWN = "ghcr.io/casperthygesen/"


def manifest_images() -> set[str]:
    spec = importlib.util.spec_from_file_location("extract_images", Path(__file__).with_name("extract-images.py"))
    extract = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(extract)
    refs: set[str] = set()
    for path in Path("k8s").rglob("*.y*ml"):
        if path.name == "helm-default-values.yaml":  # a chart's documented defaults, never deployed
            continue
        refs.update(extract.images_in(path.read_text()))
    return refs


def talos_images() -> set[str]:
    version = re.search(r"^KUBERNETES_VERSION=(\S+)", Path("talos.env").read_text(), re.M)[1]
    out = subprocess.run(["talosctl", "images", "k8s-bundle", f"--k8s-version={version}"], check=True, capture_output=True, text=True)
    return set(out.stdout.split())


def mirrored() -> set[str]:
    """host/repository:tag (host/repository@digest for a digest entry) of every entry in mirrored-images.yaml."""
    listed = yaml.safe_load(Path("mirrored-images.yaml").read_text())
    return {
        f"{host}/{repo}{'@' if str(tag).startswith('sha256:') else ':'}{tag}"
        for host, data in listed.items()
        for repo, tags in data.get("images", {}).items()
        for tag in tags
    }


def key(ref: str) -> str:
    """The form used in mirrored-images.yaml: the tag, or the digest when there is no tag."""
    name, _, digest = ref.partition("@")
    if "." not in name.split("/")[0] and ":" not in name.split("/")[0]:  # no registry: Docker Hub
        name = "docker.io/" + (name if "/" in name else "library/" + name)
    return name if re.search(r":[^/]+$", name) else f"{name}@{digest}"


def main() -> int:
    wanted = {key(r) for r in manifest_images() | talos_images() if not r.startswith(OWN)}
    missing = sorted(wanted - mirrored())
    for ref in missing:
        print(f"::error::not in mirrored-images.yaml: {ref}")
    print(f"{len(wanted)} images, {len(missing)} not mirrored")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
