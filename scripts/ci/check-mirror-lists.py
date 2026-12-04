#!/usr/bin/env python3
"""Fail if an image or Helm chart that k8s/ uses is not in its mirror list.

  check-mirror-lists.py images   the references in the manifests under k8s/ (scripts/ci/extract_images.py) and the output of
                                 `talosctl images k8s-bundle --k8s-version=$KUBERNETES_VERSION` (talos.env), against mirrored-images.yaml and mirrored-images-talos.yaml
  check-mirror-lists.py charts [dir]
                                 the url and ref.tag of every OCIRepository under dir (default k8s/, after `flux envsubst` has resolved
                                 the ${VAR:=default} registries), against mirrored-helmcharts.yaml

Needs PyYAML (and talosctl for the images).
"""
import os
import subprocess
import sys
from pathlib import Path

import extract_images as extract
import yaml

OWN = "ghcr.io/casperthygesen/"


def manifest_images() -> set[str]:
    refs: set[str] = set()
    for path in Path("k8s").rglob("*.y*ml"):
        if path.name == "helm-default-values.yaml":  # a chart's documented defaults, never deployed
            continue
        refs.update(extract.images_in(path.read_text()))
    return refs


def manifest_charts(root: str) -> set[str]:
    """host/path:tag of the chart of every OCIRepository under root."""
    charts: set[str] = set()
    for path in Path(root).rglob("*.y*ml"):
        for doc in yaml.load_all(path.read_text(), Loader=extract.Loader):
            if isinstance(doc, dict) and doc.get("kind") == "OCIRepository":
                url = doc["spec"]["url"].removeprefix("oci://")
                if "${" in url:
                    sys.exit(f"{path}: the url {url} has a Flux variable without a default, run flux envsubst first")
                charts.add(f"{url}:{doc['spec']['ref']['tag']}")
    return charts


def env_file(path: str) -> dict[str, str]:
    """KEY=value lines of an env file; blank lines and # comments are skipped."""
    lines = (line.strip() for line in Path(path).read_text().splitlines())
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


def talos_images() -> set[str]:
    version = env_file("talos.env")["KUBERNETES_VERSION"]
    out = subprocess.run(["talosctl", "images", "k8s-bundle", f"--k8s-version={version}"], check=True, capture_output=True, text=True)
    return set(out.stdout.split())


def mirrored(files: list[str]) -> set[str]:
    """host/repository:tag (host/repository@digest for a digest entry) of every entry in the mirror lists."""
    return {
        f"{host}/{repo}{'@' if str(tag).startswith('sha256:') else ':'}{tag}"
        for file in files
        for host, data in yaml.safe_load(Path(file).read_text()).items()
        for repo, tags in data.get("images", {}).items()
        for tag in tags
    }


def key(ref: str) -> str:
    """The form used in mirrored-images.yaml: the tag, or the digest when there is no tag."""
    name, _, digest = ref.partition("@")
    first, slash, _ = name.partition("/")
    if not (slash and ("." in first or ":" in first or first == "localhost")):  # no registry: Docker Hub
        name = "docker.io/" + (name if "/" in name else "library/" + name)
    has_tag = ":" in name.rpartition("/")[2]
    return name if has_tag else f"{name}@{digest}"


def summary(title: str, name: str, needed: int, missing: list[str]) -> None:
    """The step summary of the workflow run (GITHUB_STEP_SUMMARY), when there is one."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    if missing:
        lines = [f"## ❌ {title}", "", f"**{len(missing)} of {needed} are not in `{name}`.** Add them to mirrored-images.yaml or mirrored-helmcharts.yaml (one tag per line, with a `# renovate:` comment; `make update-mirror-talos` writes mirrored-images-talos.yaml):", ""]
        lines += [f"- `{ref}`" for ref in missing]
    else:
        lines = [f"## ✅ {title}", "", f"All {needed} are in `{name}`."]
    with open(path, "a") as f:
        f.write("\n".join(lines) + "\n")


def main() -> int:
    modes = {
        "images": ("Images are in the mirror lists", ["mirrored-images.yaml", "mirrored-images-talos.yaml"], lambda: manifest_images() | talos_images()),
        "charts": ("Helm charts are in the mirror list", ["mirrored-helmcharts.yaml"], lambda: manifest_charts(root)),
    }
    if len(sys.argv) not in (2, 3) or sys.argv[1] not in modes:
        sys.exit(__doc__)
    root = sys.argv[2] if len(sys.argv) == 3 else "k8s"
    title, files, collect = modes[sys.argv[1]]
    name = " and ".join(files)
    wanted = {key(r) for r in collect() if not r.startswith(OWN)}
    missing = sorted(wanted - mirrored(files))
    for ref in missing:
        print(f"::error::not in {name}: {ref}")
    print(f"{name}: {len(wanted)} needed, {len(missing)} missing")
    summary(title, name, len(wanted), missing)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
