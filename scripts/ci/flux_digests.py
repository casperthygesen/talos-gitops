"""The digests of the Flux controller images, from the distribution artifact that k8s/clusters/homelab/flux-instance.yaml pins by digest.

The controllers are rendered with a tag only (`flux install`, `flux-operator build instance`). The artifact lists each with its digest, which is
what the operator pins in the cluster; the digest is covered by the pin of the artifact, not read from a tag that can move. Needs PyYAML and flux.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

FLUX_INSTANCE = Path("k8s/clusters/homelab/flux-instance.yaml")


def distribution_digests() -> dict[str, str]:
    """name:tag -> digest of the images in the distribution artifact of the homelab FluxInstance (the upstream variant)."""
    distribution = yaml.safe_load(FLUX_INSTANCE.read_text())["spec"]["distribution"]
    artifact = distribution["artifact"]
    if "@sha256:" not in artifact:
        sys.exit(f"{FLUX_INSTANCE}: distribution.artifact is not pinned by digest")
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["flux", "pull", "artifact", artifact, "-o", tmp], check=True, stdout=subprocess.DEVNULL)
        listing = Path(tmp) / "flux-images" / f"v{distribution['version']}" / "upstream-alpine.yaml"
        entries = yaml.safe_load(listing.read_text())["images"]
    return {f"{e['name']}:{e['newTag']}": e["digest"] for e in entries}
