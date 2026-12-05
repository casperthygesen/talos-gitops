#!/usr/bin/env python3
"""Verifies the cosign signature that an upstream image carries, as far as mirror-verify.yaml says how.

Usage: upstream_verify.py <registry/repository> <digest> [<rules file>]

The first rule that lists the repository applies (an entry ending in /* matches everything below it). The result goes to
$GITHUB_OUTPUT as status=verified|failed|none (none: no rule, the image is not expected to be signed) and rule=<identity or key>.
A failed check fails the script only for a rule with `enforce: true`; otherwise it is a warning and the copy goes on.
Needs PyYAML and cosign.
"""
import os
import subprocess
import sys
from pathlib import Path

import yaml

FLAGS = (
    "certificate-identity",
    "certificate-identity-regexp",
    "certificate-oidc-issuer",
    "certificate-oidc-issuer-regexp",
    "key",
    "signature-digest-algorithm",
)
BOOLEAN_FLAGS = ("insecure-ignore-tlog",)


def find_rule(rules: list[dict], repo: str) -> dict | None:
    for rule in rules:
        for pattern in rule["repos"]:
            if repo == pattern or (pattern.endswith("/*") and repo.startswith(pattern[:-1])):
                return rule
    return None


def cosign_args(rule: dict, ref: str) -> list[str]:
    unknown = set(rule) - set(FLAGS) - set(BOOLEAN_FLAGS) - {"repos", "enforce"}
    if unknown:
        raise ValueError(f"unknown keys in a rule: {sorted(unknown)}")
    args = ["cosign", "verify"]
    for flag in FLAGS:
        if flag in rule:
            args += [f"--{flag}", str(rule[flag])]
    args += [f"--{flag}={str(bool(rule[flag])).lower()}" for flag in BOOLEAN_FLAGS if flag in rule]
    return args + [ref]


def describe(rule: dict) -> str:
    return str(rule.get("certificate-identity") or rule.get("certificate-identity-regexp") or rule.get("key") or "")


def output(status: str, rule: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"status={status}\nrule={rule}\n")


def main() -> int:
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    repo, digest = sys.argv[1], sys.argv[2]
    rules = yaml.safe_load(Path(sys.argv[3] if len(sys.argv) == 4 else "mirror-verify.yaml").read_text()).get("rules") or []
    rule = find_rule(rules, repo)
    if rule is None:
        print(f"No rule for {repo}: its upstream signature is not checked")
        output("none", "")
        return 0
    result = subprocess.run(cosign_args(rule, f"{repo}@{digest}"), capture_output=True, text=True)
    if result.returncode == 0:
        print(f"The signature of {repo}@{digest} verifies ({describe(rule)})")
        output("verified", describe(rule))
        return 0
    detail = (result.stderr or result.stdout).strip().splitlines()[-1:] or [""]
    level = "error" if rule.get("enforce") else "warning"
    print(f"::{level}::{repo}@{digest} has no upstream signature that verifies ({describe(rule)}): {detail[0]}")
    output("failed", describe(rule))
    return 1 if rule.get("enforce") else 0


if __name__ == "__main__":
    sys.exit(main())
