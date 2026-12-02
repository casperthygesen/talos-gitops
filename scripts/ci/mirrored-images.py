#!/usr/bin/env python3
"""Fail if an image or Helm chart that k8s/ uses, or an image that Talos pulls, is not in the mirror lists.

Images: the references in the manifests under k8s/ (scripts/ci/extract-images.py) and the output of
`talosctl images k8s-bundle --k8s-version=$KUBERNETES_VERSION` (talos.env), against mirrored-images.yaml.
Charts: the url and ref.tag of every OCIRepository under k8s/, against mirrored-helmcharts.yaml. Needs PyYAML and talosctl.
"""
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

OWN = "ghcr.io/casperthygesen/"


def extract_images():
    spec = importlib.util.spec_from_file_location("extract_images", Path(__file__).with_name("extract-images.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def manifest_images() -> set[str]:
    extract = extract_images()
    refs: set[str] = set()
    for path in Path("k8s").rglob("*.y*ml"):
        if path.name == "helm-default-values.yaml":  # a chart's documented defaults, never deployed
            continue
        refs.update(extract.images_in(path.read_text()))
    return refs


def manifest_charts() -> set[str]:
    """host/path:tag of the chart of every OCIRepository (the ${VAR:=default} registry resolves to its default)."""
    extract = extract_images()
    charts: set[str] = set()
    for path in Path("k8s").rglob("*.y*ml"):
        for doc in yaml.load_all(path.read_text(), Loader=extract.Loader):
            if isinstance(doc, dict) and doc.get("kind") == "OCIRepository":
                url = extract.resolve_defaults(doc["spec"]["url"]).removeprefix("oci://")
                charts.add(f"{url}:{doc['spec']['ref']['tag']}")
    return charts


def talos_images() -> set[str]:
    version = re.search(r"^KUBERNETES_VERSION=(\S+)", Path("talos.env").read_text(), re.M)[1]
    out = subprocess.run(["talosctl", "images", "k8s-bundle", f"--k8s-version={version}"], check=True, capture_output=True, text=True)
    return set(out.stdout.split())


def mirrored(file: str) -> set[str]:
    """host/repository:tag (host/repository@digest for a digest entry) of every entry in a mirror list."""
    listed = yaml.safe_load(Path(file).read_text())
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


def summary(rows: list[tuple[str, int, list[str]]]) -> None:
    """The step summary of the workflow run (GITHUB_STEP_SUMMARY), when there is one: (what, how many, the missing ones) per list."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    lines = ["## Mirror lists check", ""]
    for name, _, missing in rows:
        if missing:
            lines += [f"❌ **{len(missing)} entries are not in `{name}`.** Add them (one tag per line, with a `# renovate:` comment):", ""]
            lines += [f"- `{ref}`" for ref in missing] + [""]
    if not any(missing for _, _, missing in rows):
        lines += ["✅ Everything is in the mirror lists.", ""]
    lines += ["| List | Entries needed | Missing |", "| --- | ---: | ---: |"]
    lines += [f"| `{name}` | {count} | {len(missing)} |" for name, count, missing in rows]
    with open(path, "a") as f:
        f.write("\n".join(lines) + "\n")


def main() -> int:
    images = {key(r) for r in manifest_images() | talos_images() if not r.startswith(OWN)}
    charts = {key(r) for r in manifest_charts() if not r.startswith(OWN)}
    rows = []
    for name, wanted in (("mirrored-images.yaml", images), ("mirrored-helmcharts.yaml", charts)):
        missing = sorted(wanted - mirrored(name))
        for ref in missing:
            print(f"::error::not in {name}: {ref}")
        print(f"{name}: {len(wanted)} needed, {len(missing)} missing")
        rows.append((name, len(wanted), missing))
    summary(rows)
    return 1 if any(missing for _, _, missing in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
