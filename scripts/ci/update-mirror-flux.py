#!/usr/bin/env python3
"""Set the entries of the Flux controllers in .github/mirror/mirrored-images.yaml to the digests of distribution.version in the FluxInstance.

  update-mirror-flux.py

The controllers are those `flux-operator build instance` makes of k8s/clusters/homelab/flux-instance.yaml, each with the digest that the
distribution artifact lists for its tag (scripts/ci/flux_digests.py). Every controller must already have an entry, which is rewritten in
place: a new one needs its verify rule and comments by hand. Needs PyYAML, flux and flux-operator (it reuses check-mirror-lists.py).
"""
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script directory out
import mirror_list  # noqa: E402

LIST = Path(".github/mirror/mirrored-images.yaml")

_spec = importlib.util.spec_from_file_location("check_mirror_lists", Path(__file__).with_name("check-mirror-lists.py"))
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def main() -> None:
    lines = LIST.read_text().splitlines()
    for ref in sorted(check.flux_images()):
        repository = check.extract.repository(ref)
        found = [i for i, repo, _ in mirror_list.entries(lines) if repo == repository]
        if len(found) != 1:
            sys.exit(f"{LIST}: expected one entry for {repository}, add it by hand")
        tag = check.extract.mirror_key(ref).rpartition(":")[2]
        lines[found[0]] = mirror_list.digest_entry(ref.partition("@")[2], tag)
    LIST.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
