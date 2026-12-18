#!/usr/bin/env python3
"""Rewrite the tag entries of a mirror list that a manifest under k8s/ pins as tag@digest into digest entries.

  migrate-mirror-digests.py images   .github/mirror/mirrored-images.yaml
  migrate-mirror-digests.py charts   .github/mirror/mirrored-helmcharts.yaml (the ref.digest of the OCIRepositories and the FluxInstance artifact)

`- "v1.2.3"` becomes `- "sha256:<hex>" # v1.2.3`, the digest being the one the manifests pin (scripts/ci/pinned_digests.py). An entry that no
manifest pins stays as it is and is reported, as is one that the manifests pin at several digests. Needs PyYAML.
"""
import importlib.util
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script directory out
import mirror_list  # noqa: E402
import pinned_digests  # noqa: E402


def chart_pins() -> dict[str, set[str]]:
    """{host/path:tag: digests} of the charts under k8s/, with the Flux variables of their urls at their defaults (what `flux envsubst` does in CI)."""
    spec = importlib.util.spec_from_file_location("check_mirror_lists", Path(__file__).with_name("check-mirror-lists.py"))
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    pins: dict[str, set[str]] = {}
    with tempfile.TemporaryDirectory() as tmp:
        for i, path in enumerate(Path("k8s").rglob("*.y*ml")):
            text = path.read_text()
            if "OCIRepository" in text or "FluxInstance" in text:
                (Path(tmp) / f"{i}.yaml").write_text(re.sub(r"\$\{\w+:=([^}]*)\}", r"\1", text))
        for ref in check.manifest_charts(tmp):
            if "@" in ref:
                pins.setdefault(check.extract.mirror_key(ref), set()).add(ref.partition("@")[2])
    return pins


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in ("images", "charts"):
        sys.exit(__doc__)
    path = Path(".github/mirror/mirrored-images.yaml" if sys.argv[1] == "images" else ".github/mirror/mirrored-helmcharts.yaml")
    pins = pinned_digests.pins() if sys.argv[1] == "images" else chart_pins()
    lines = path.read_text().splitlines()
    converted = 0
    for i, repo, value in list(mirror_list.entries(lines)):
        if value.startswith("sha256:"):
            continue
        digests = pins.get(f"{repo}:{value}", set())
        if len(digests) == 1:
            lines[i] = mirror_list.digest_entry(next(iter(digests)), value)
            converted += 1
        else:
            print(f"kept {repo}:{value}: " + ("no manifest pins it" if not digests else f"pinned at {len(digests)} digests: {', '.join(sorted(digests))}"))
    path.write_text("\n".join(lines) + "\n")
    print(f"{converted} entries rewritten")


if __name__ == "__main__":
    main()
