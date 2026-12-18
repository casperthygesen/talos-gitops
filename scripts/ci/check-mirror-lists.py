#!/usr/bin/env python3
"""Fail if an image or Helm chart that k8s/ uses is not in its mirror list.

  check-mirror-lists.py images   the references in the manifests under k8s/ (scripts/ci/extract_images.py), the output of
                                 `talosctl images k8s-bundle --k8s-version=$KUBERNETES_VERSION` (.github/mirror/talos.env) and the controllers
                                 that `flux-operator build instance` makes of the FluxInstance, against .github/mirror/mirrored-images.yaml
                                 and .github/mirror/mirrored-images-talos.yaml. An image that a manifest pins as tag@digest needs the
                                 digest entry (`- "sha256:<hex>" # <tag>`): nodes pull the digest, which a tag entry cannot promise once
                                 upstream moves the tag. The tag entry is for a reference without a digest, and for the images of Talos,
                                 which it pulls by tag.
  check-mirror-lists.py charts [dir]
                                 the url and ref.tag of every OCIRepository, and the distribution.artifact of the FluxInstance, under dir (default k8s/, after `flux envsubst` has resolved
                                 the ${VAR:=default} registries), against .github/mirror/mirrored-helmcharts.yaml; as for the images, a chart
                                 with a ref.digest (and the FluxInstance artifact) needs the digest entry

Both modes also fail for a repository of their lists that no rule of .github/mirror/mirror-verify.yaml matches
(scripts/ci/upstream_verify.py): the mirror copies an image only with a rule for it.

Needs PyYAML (and talosctl, flux and flux-operator for the images).
"""
import os
import subprocess
import sys
from pathlib import Path

import extract_images as extract
import flux_digests
import upstream_verify
import yaml


def manifest_images() -> set[str]:
    refs: set[str] = set()
    for path in Path("k8s").rglob("*.y*ml"):
        if path.name == "helm-default-values.yaml":  # a chart's documented defaults, never deployed
            continue
        text = path.read_text()
        refs.update(extract.images_in(text))
        refs.update(extract.pinned_images(text))
    return refs


def manifest_charts(root: str) -> set[str]:
    """host/path:tag@digest of the chart of every OCIRepository under root (without @digest when the ref has none)."""
    charts: set[str] = set()
    for path in Path(root).rglob("*.y*ml"):
        for doc in yaml.load_all(path.read_text(), Loader=extract.Loader):
            if isinstance(doc, dict) and doc.get("kind") == "OCIRepository":
                url = doc["spec"]["url"].removeprefix("oci://")
                if "${" in url:
                    sys.exit(f"{path}: the url {url} has a Flux variable without a default, run flux envsubst first")
                ref = doc["spec"]["ref"]
                charts.add(f"{url}:{ref['tag']}" + (f"@{ref['digest']}" if ref.get("digest") else ""))
            elif isinstance(doc, dict) and doc.get("kind") == "FluxInstance" and doc["spec"]["distribution"].get("artifact"):
                # oci://<host>/<path>:<tag>@<digest>
                charts.add(doc["spec"]["distribution"]["artifact"].removeprefix("oci://"))
    return charts


def env_file(path: str) -> dict[str, str]:
    """KEY=value lines of an env file; blank lines and # comments are skipped."""
    lines = (line.strip() for line in Path(path).read_text().splitlines())
    return dict(line.split("=", 1) for line in lines if line and not line.startswith("#"))


def talos_images() -> set[str]:
    version = env_file(".github/mirror/talos.env")["KUBERNETES_VERSION"]
    out = subprocess.run(["talosctl", "images", "k8s-bundle", f"--k8s-version={version}"], check=True, capture_output=True, text=True)
    return set(out.stdout.split())


def flux_images() -> set[str]:
    """The controller images of the FluxInstance, as name:tag@digest. The operator works them out in the cluster, so no manifest names them."""
    out = subprocess.run(["flux-operator", "build", "instance", "-f", flux_digests.FLUX_INSTANCE], check=True, capture_output=True, text=True)
    digests = flux_digests.distribution_digests()
    refs = {ref.partition("@")[0] for ref in extract.images_in(out.stdout)}
    unknown = sorted(refs - digests.keys())
    if unknown:
        sys.exit(f"not in the distribution artifact of {flux_digests.FLUX_INSTANCE}: {', '.join(unknown)}")
    return {f"{ref}@{digests[ref]}" for ref in refs}


def required(refs: set[str]) -> dict[str, str]:
    """{list entry: reference as name:tag} for the references of manifests: the digest entry of an image that any manifest pins
    (a vendored tag that a kustomize patch replaces is that pin too), else the tag entry."""
    pinned: dict[str, set[str]] = {}
    for ref in refs:
        if "@" in ref:
            pinned.setdefault(extract.mirror_key(ref), set()).add(extract.digest_key(ref))
    return {entry: key for key in map(extract.mirror_key, refs) for entry in pinned.get(key, {key})}


def mirrored(files: list[str]) -> set[str]:
    """host/repository:tag (host/repository@digest for a digest entry) of every entry in the mirror lists."""
    return {
        f"{host}/{repo}{'@' if str(tag).startswith('sha256:') else ':'}{tag}"
        for file in files
        for host, data in yaml.safe_load(Path(file).read_text()).items()
        for repo, tags in data.get("images", {}).items()
        for tag in tags
    }


def images_wanted() -> dict[str, str]:
    """The manifests and the Flux controllers as `required` sees them; the images of Talos by tag, as it pulls them."""
    return {**required(manifest_images() | flux_images()), **{key: key for key in map(extract.mirror_key, talos_images())}}


def without_rule(files: list[str], rules_file: str = ".github/mirror/mirror-verify.yaml") -> list[str]:
    """host/repository of every entry in the mirror lists that no rule of the verify rules matches."""
    rules = yaml.safe_load(Path(rules_file).read_text()).get("rules") or []
    repos = {
        f"{host}/{repo}"
        for file in files
        for host, data in yaml.safe_load(Path(file).read_text()).items()
        for repo in data.get("images", {})
    }
    return sorted(repo for repo in repos if upstream_verify.find_rule(rules, repo) is None)


def summary(title: str, name: str, needed: int, missing: list[str], unruled: list[str]) -> None:
    """The step summary of the workflow run (GITHUB_STEP_SUMMARY), when there is one."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    if missing or unruled:
        lines = [f"## ❌ {title}", ""]
        if missing:
            lines += [f'**{len(missing)} of {needed} are not in `{name}`.** Add them to .github/mirror/mirrored-images.yaml or .github/mirror/mirrored-helmcharts.yaml (one entry per line, with a `# renovate:` comment: `- "sha256:<hex>" # <tag>` for what a manifest pins by digest, else `- "<tag>"`; `make update-mirror-talos` writes .github/mirror/mirrored-images-talos.yaml):', ""]
            lines += [f"- `{ref}`" for ref in missing]
        if unruled:
            lines += ["", f"**{len(unruled)} repositories have no rule in `.github/mirror/mirror-verify.yaml`.** Add a rule (a signature check, or `unsigned: true` with the reason):", ""]
            lines += [f"- `{repo}`" for repo in unruled]
    else:
        lines = [f"## ✅ {title}", "", f"All {needed} are in `{name}`, and every repository has a verify rule."]
    with open(path, "a") as f:
        f.write("\n".join(lines) + "\n")


def main() -> int:
    modes = {
        "images": ("Images are in the mirror lists", [".github/mirror/mirrored-images.yaml", ".github/mirror/mirrored-images-talos.yaml"], lambda: images_wanted()),
        "charts": ("Helm charts are in the mirror list", [".github/mirror/mirrored-helmcharts.yaml"], lambda: required(manifest_charts(root))),
    }
    if len(sys.argv) not in (2, 3) or sys.argv[1] not in modes:
        sys.exit(__doc__)
    root = sys.argv[2] if len(sys.argv) == 3 else "k8s"
    title, files, collect = modes[sys.argv[1]]
    name = " and ".join(files)
    wanted = collect()
    missing = sorted(set(wanted) - mirrored(files))
    shown = [entry if wanted[entry] == entry else f"{entry} ({wanted[entry]})" for entry in missing]
    for item in shown:
        print(f"::error::not in {name}: {item}")
    print(f"{name}: {len(wanted)} needed, {len(missing)} missing")
    unruled = without_rule(files)
    for repo in unruled:
        print(f"::error::no rule in .github/mirror/mirror-verify.yaml for {repo}")
    print(f"{name}: {len(unruled)} repositories without a verify rule")
    summary(title, name, len(wanted), shown, unruled)
    return 1 if missing or unruled else 0


if __name__ == "__main__":
    sys.exit(main())
