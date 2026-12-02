#!/usr/bin/env python3
"""Delete the old versions of the mirror packages (ghcr.io/<owner>/mirror/**), keeping what is still needed.

Kept in every package:
  - a version at a digest that k8s/ or images/ pins, or tagged with a tag mirrored-images.yaml lists
  - the KEEP newest tagged versions
  - the untagged versions a kept manifest list points to (deleting one breaks the list)
  - the signature (sha256-<hex>.sig) of a kept version
Everything else goes. Without --delete it only prints what it would delete.

Needs: gh (GH_TOKEN with packages: write), crane (logged in to ghcr.io), the owner as OWNER.
"""
import json
import os
import re
import subprocess
import sys
import urllib.parse

OWNER = os.environ["OWNER"]
KEEP = 5
SIGNATURE = re.compile(r"^sha256-([0-9a-f]{64})\.(sig|att|sbom)$")
ROOT = os.path.dirname(os.path.abspath(__file__))


def run(*cmd: str) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def mirror_script(mode: str) -> list[str]:
    return run(os.path.join(ROOT, "mirrored-images.py"), mode).split()


def api(path: str) -> list[dict]:
    """A paginated GET: gh prints one JSON array per page."""
    out = run("gh", "api", "--paginate", path)
    return [item for page in re.split(r"(?<=\])\s*(?=\[)", out.strip()) for item in json.loads(page)]


def children(package: str, digest: str) -> set[str]:
    """The digests a manifest list points to (none for a plain image)."""
    manifest = json.loads(run("crane", "manifest", f"ghcr.io/{OWNER}/{package}@{digest}"))
    return {m["digest"] for m in manifest.get("manifests", [])}


def main() -> int:
    delete = "--delete" in sys.argv[1:]
    pinned = set(mirror_script("digests"))
    wanted_refs = mirror_script("refs")
    if not pinned or not wanted_refs:
        print("::error::no pinned digests or mirror references found: refusing to delete anything")
        return 1
    wanted_tags: dict[str, set[str]] = {}
    for ref in wanted_refs:
        repo, _, tag = ref.removeprefix("ghcr.io/" + OWNER + "/").rpartition(":")
        if repo and "@" not in ref:
            wanted_tags.setdefault(repo, set()).add(tag)

    failed = False
    packages = [p["name"] for p in api(f"/users/{OWNER}/packages?package_type=container&per_page=100") if p["name"].startswith("mirror/")]
    print(f"{len(packages)} mirror packages")
    for package in sorted(packages):
        versions = api(f"/users/{OWNER}/packages/container/{urllib.parse.quote(package, safe='')}/versions?per_page=100")
        by_digest = {v["name"]: v for v in versions}
        tags = lambda v: v["metadata"]["container"]["tags"]  # noqa: E731
        keep: set[str] = set()
        tagged = []
        for v in versions:
            if v["name"] in pinned or set(tags(v)) & wanted_tags.get(package, set()):
                keep.add(v["name"])
            if tags(v) and not all(SIGNATURE.match(t) for t in tags(v)):
                tagged.append(v)
        for v in sorted(tagged, key=lambda v: v["created_at"], reverse=True)[:KEEP]:
            keep.add(v["name"])
        try:
            for digest in list(keep):
                keep |= children(package, digest)
        except subprocess.CalledProcessError as e:
            print(f"::error::{package}: cannot read a kept manifest, skipping the package: {e.stderr.strip()}")
            failed = True
            continue
        for v in versions:
            if any((m := SIGNATURE.match(t)) and f"sha256:{m[1]}" in keep for t in tags(v)):
                keep.add(v["name"])
        doomed = [v for v in versions if v["name"] not in keep]
        print(f"{package}: {len(versions)} versions, keeping {len(keep & by_digest.keys())}, deleting {len(doomed)}")
        for v in doomed:
            print(f"  {'delete' if delete else 'would delete'} {v['name']} {tags(v)}")
            if delete:
                result = subprocess.run(
                    ["gh", "api", "-X", "DELETE", f"/users/{OWNER}/packages/container/{urllib.parse.quote(package, safe='')}/versions/{v['id']}"],
                    capture_output=True, text=True,
                )
                if result.returncode:
                    print(f"::error::{package} {v['name']}: {result.stderr.strip()}")
                    failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
