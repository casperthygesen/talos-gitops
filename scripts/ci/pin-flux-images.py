#!/usr/bin/env python3
"""Add the digest to every Flux controller image of the manifests on stdin and print them: `image: <name>:<tag>` becomes `<name>:<tag>@<digest>`.

  flux install --export | pin-flux-images.py > gotk-components.yaml

The digests come from the distribution artifact of the homelab FluxInstance (scripts/ci/flux_digests.py). An image that the artifact does
not list is an error. Needs PyYAML and flux.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script directory out
import flux_digests  # noqa: E402

IMAGE = re.compile(r"^(\s+image: )(ghcr\.io/fluxcd/[a-z-]+:[\w.-]+)$", re.MULTILINE)


def main() -> None:
    digests = flux_digests.distribution_digests()

    def pin(match: re.Match) -> str:
        if match[2] not in digests:
            sys.exit(f"{match[2]} is not in the distribution artifact of {flux_digests.FLUX_INSTANCE}")
        return f"{match[1]}{match[2]}@{digests[match[2]]}"

    sys.stdout.write(IMAGE.sub(pin, sys.stdin.read()))


if __name__ == "__main__":
    main()
