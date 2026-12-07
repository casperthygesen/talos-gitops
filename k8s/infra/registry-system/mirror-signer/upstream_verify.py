#!/usr/bin/env python3
"""Verifies the cosign signature that an upstream image carries, as far as .github/mirror/mirror-verify.yaml says how.

Usage: upstream_verify.py <registry/repository> <digest> [<rules file>]

The first rule whose `repos` has a glob that matches the repository applies. The result goes to $GITHUB_OUTPUT as
status=verified|failed|unsigned|none (unsigned: the rule says the image has no signature; none: no rule) and rule=<identity or key>.
A failed check fails the script unless the rule has `enforce: false`. Needs PyYAML and cosign.
"""
import fnmatch
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

GITHUB_ISSUER = "https://token.actions.githubusercontent.com"
FLAGS = (
    "certificate-identity",
    "certificate-identity-regexp",
    "certificate-oidc-issuer",
    "certificate-oidc-issuer-regexp",
    "key",
    "signature-digest-algorithm",
)
BOOLEAN_FLAGS = ("insecure-ignore-tlog", "new-bundle-format")
KEYS = {"repos", "enforce", "unsigned", "github", "workflow", "any-ref"} | set(FLAGS) | set(BOOLEAN_FLAGS)


def patterns(rule: dict) -> list[str]:
    """repos is one glob or a list of them."""
    return [rule["repos"]] if isinstance(rule["repos"], str) else rule["repos"]


def find_rule(rules: list[dict], repo: str) -> dict | None:
    for rule in rules:
        if any(fnmatch.fnmatchcase(repo, pattern) for pattern in patterns(rule)):
            return rule
    return None


def regexp_escape(text: str) -> str:
    return re.sub(r"([.+*?()|\[\]{}^$\\])", r"\\\1", text)


def github_identity(repo: str, workflow: str, any_ref: bool) -> str:
    """The workflow that signs: https://github.com/<repo>/.github/workflows/<workflow>@<ref>; a release tag unless any-ref."""
    ref = "refs/(heads|tags)/.+" if any_ref else "refs/tags/v.+"
    return f"^https://github\\.com/{regexp_escape(repo)}/\\.github/workflows/{regexp_escape(workflow)}@{ref}$"


def cosign_args(rule: dict, ref: str) -> list[str]:
    unknown = set(rule) - KEYS
    if unknown:
        raise ValueError(f"unknown keys in a rule: {sorted(unknown)}")
    flags = {flag: str(rule[flag]) for flag in FLAGS if flag in rule}
    if "github" in rule:
        if "certificate-identity" in flags or "certificate-identity-regexp" in flags:
            raise ValueError("github sets the identity already")
        flags["certificate-identity-regexp"] = github_identity(rule["github"], rule["workflow"], bool(rule.get("any-ref")))
        flags.setdefault("certificate-oidc-issuer", GITHUB_ISSUER)
    args = ["cosign", "verify"]
    for flag, value in flags.items():
        args += [f"--{flag}", value]
    args += [f"--{flag}={str(bool(rule[flag])).lower()}" for flag in BOOLEAN_FLAGS if flag in rule]
    return args + [ref]


def describe(rule: dict) -> str:
    if "github" in rule:
        return f"{rule['github']} {rule['workflow']}"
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
    rules = yaml.safe_load(Path(sys.argv[3] if len(sys.argv) == 4 else ".github/mirror/mirror-verify.yaml").read_text()).get("rules") or []
    rule = find_rule(rules, repo)
    if rule is None:
        print(f"No rule for {repo}: its upstream signature is not checked")
        output("none", "")
        return 0
    if rule.get("unsigned"):
        print(f"{repo} publishes no signature (.github/mirror/mirror-verify.yaml)")
        output("unsigned", "")
        return 0
    result = subprocess.run(cosign_args(rule, f"{repo}@{digest}"), capture_output=True, text=True)
    if result.returncode == 0:
        print(f"The signature of {repo}@{digest} verifies ({describe(rule)})")
        output("verified", describe(rule))
        return 0
    detail = (result.stderr or result.stdout).strip().splitlines()[-1:] or [""]
    enforce = rule.get("enforce", True)
    print(f"::{'error' if enforce else 'warning'}::{repo}@{digest} has no upstream signature that verifies ({describe(rule)}): {detail[0]}")
    output("failed", describe(rule))
    return 1 if enforce else 0


if __name__ == "__main__":
    sys.exit(main())
