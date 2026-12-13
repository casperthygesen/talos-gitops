#!/usr/bin/env python3
"""Fails when kind would apply a Secret that exists only encrypted.

kind has no SOPS key, so k8s/clusters/kind/kustomization.yaml patches every Flux Kustomization to delete the SOPS Secrets by name.
One that is missing keeps its Kustomization from becoming Ready, and the e2e job waits out its timeout. This builds the directory of
every Kustomization of the homelab cluster that decrypts, and lists the SOPS Secrets that no delete patch names. A Kustomization that
kind suspends (by name or by label) is skipped. Usage: check_kind_sops_secrets.py. Needs PyYAML and kustomize.
"""
import re
import subprocess
import sys
from pathlib import Path

import yaml

KIND = Path("k8s/clusters/kind/kustomization.yaml")
HOMELAB = Path("k8s/clusters/homelab")


def patches_of(kustomization: dict):
    for entry in kustomization.get("patches", []):
        yield entry.get("target", {}), yaml.safe_load(entry["patch"])


def kind_rules():
    """(Secret names that kind deletes, name regexes and label selectors of the Kustomizations that kind suspends)."""
    deleted, by_name, by_label = set(), [], []
    for target, patch in patches_of(yaml.safe_load(KIND.read_text())):
        if target.get("kind") != "Kustomization" or not isinstance(patch, dict):  # a JSON patch (a list) deletes and suspends nothing
            continue
        spec = patch.get("spec", {})
        if spec.get("suspend"):
            if "name" in target:
                by_name.append(re.compile(target["name"]))
            if "labelSelector" in target:
                by_label.append(target["labelSelector"])
        for nested in spec.get("patches", []):
            body = yaml.safe_load(nested["patch"])
            if isinstance(body, dict) and body.get("$patch") == "delete" and nested["target"].get("kind") == "Secret":
                deleted.add(nested["target"]["name"])
    return deleted, by_name, by_label


def encrypted_resource_names(path: str):
    built = subprocess.run(["kustomize", "build", path], check=True, capture_output=True, text=True).stdout
    return [d["metadata"]["name"] for d in yaml.safe_load_all(built) if d and d.get("kind") == "Secret" and "sops" in d]


def main() -> int:
    deleted, by_name, by_label = kind_rules()
    failed = False
    for file in sorted(HOMELAB.glob("*.y*ml")):
        for doc in yaml.safe_load_all(file.read_text()):
            if not doc or doc.get("kind") != "Kustomization" or "kustomize.toolkit.fluxcd.io" not in doc.get("apiVersion", ""):
                continue
            name, spec = doc["metadata"]["name"], doc["spec"]
            labels = doc["metadata"].get("labels", {})
            if "decryption" not in spec or any(r.search(name) for r in by_name):
                continue
            if any(f"{k}={v}" in by_label for k, v in labels.items()):
                continue
            path = re.sub(r"^(\.\./)+", "", spec["path"])
            for resource_name in encrypted_resource_names(path):
                if resource_name not in deleted:
                    print(f"::error file={KIND}::Secret {resource_name} ({path}, Kustomization {name}) is SOPS encrypted and kind does not delete it", file=sys.stderr)
                    failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
