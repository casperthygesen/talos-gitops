#!/usr/bin/env python3
"""Prints {"<new reference>": "<reference it replaces>"} as JSON, in the form of the mirror lists (extract_images.mirror_key).

Usage: old-refs.py <file>...

Each file holds the JSON arrays that extract_images.py printed, one after the other. Only images that replace another tag of
the same repository are listed. mirror-list.yaml scans both for the comparison in the scan comment. Needs PyYAML.
"""
import json
import sys
from pathlib import Path

import extract_images as extract


def main() -> None:
    decoder = json.JSONDecoder()
    old_refs: dict[str, str] = {}
    for path in sys.argv[1:]:
        text = Path(path).read_text()
        pos = 0
        while pos < len(text):
            if text[pos].isspace():
                pos += 1
                continue
            entries, pos = decoder.raw_decode(text, pos)
            old_refs.update({extract.mirror_key(e["ref"]): extract.mirror_key(e["oldref"]) for e in entries if e["oldref"]})
    print(json.dumps(old_refs, separators=(",", ":")))


if __name__ == "__main__":
    main()
