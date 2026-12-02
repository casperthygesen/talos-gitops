#!/usr/bin/env python3
"""Fail if an image that k8s/ uses, or that Talos pulls, is not in mirrored-images.yaml.

The images are the references in the manifests under k8s/ (scripts/ci/extract-images.py) and the output of
`talosctl images k8s-bundle --k8s-version=$KUBERNETES_VERSION` (talos.env). Needs PyYAML and talosctl.
"""
import importlib.util
import os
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


def summary(manifests: int, talos: int, missing: list[str]) -> None:
    """The step summary of the workflow run (GITHUB_STEP_SUMMARY), when there is one."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["## Mirrored images check", ""]
    if missing:
        lines += [f"❌ **{len(missing)} images are not in `mirrored-images.yaml`.** Add them (one tag per line, with a `# renovate:` comment):", ""]
        lines += [f"- `{ref}`" for ref in missing]
    else:
        lines.append("✅ Every image is in `mirrored-images.yaml`.")
    lines += ["", "| Source | Images |", "| --- | ---: |", f"| Manifests in `k8s/` | {manifests} |", f"| Talos (`talosctl images k8s-bundle`) | {talos} |", ""]
    with open(path, "a") as f:
        f.write("\n".join(lines) + "\n")


def main() -> int:
    from_manifests = {key(r) for r in manifest_images() if not r.startswith(OWN)}
    from_talos = {key(r) for r in talos_images() if not r.startswith(OWN)}
    missing = sorted((from_manifests | from_talos) - mirrored())
    for ref in missing:
        print(f"::error::not in mirrored-images.yaml: {ref}")
    print(f"{len(from_manifests | from_talos)} images, {len(missing)} not mirrored")
    summary(len(from_manifests), len(from_talos), missing)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
