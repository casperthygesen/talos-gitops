#!/usr/bin/env python3
"""Set the tags of the Flux controllers in .github/mirror/mirrored-images.yaml to those of distribution.version in the FluxInstance.

The controllers are the output of `flux-operator build instance` (flux-operator from mise.toml), the same one
scripts/ci/check-mirror-lists.py requires in the mirror lists. Only the tags of the existing entries are rewritten.

  update-mirror-flux.py

Needs PyYAML and flux-operator (it reuses check-mirror-lists.py).
"""
import importlib.util
import re
import sys
from pathlib import Path

LIST = Path(".github/mirror/mirrored-images.yaml")

_spec = importlib.util.spec_from_file_location("check_mirror_lists", Path(__file__).with_name("check-mirror-lists.py"))
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


def main() -> None:
    text = LIST.read_text()
    for ref in sorted(check.extract.mirror_key(r) for r in check.flux_images()):
        name, _, tag = ref.rpartition(":")
        repo = name.partition("/")[2]
        # the key of the repository, its comment lines, then its one tag
        text, found = re.subn(rf'(?m)^(    {re.escape(repo)}:\n(?:      #.*\n)*      - ")[^"\n]*"', rf'\g<1>{tag}"', text)
        if found != 1:
            sys.exit(f'{LIST}: expected one entry for {name} with one "tag", add it by hand')
    LIST.write_text(text)


if __name__ == "__main__":
    main()
