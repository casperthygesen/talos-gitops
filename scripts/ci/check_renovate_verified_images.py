#!/usr/bin/env python3
"""Fail if the Renovate rules that let docker patch bumps automerge disagree with .github/mirror/mirror-verify.yaml.

Renovate cannot read mirror-verify.yaml, so .github/renovate.json5 repeats it in two packageRules (docker datasource, patch updates,
automerge false):

  negated list   "!<glob>" for our own images and for the repos of every rule of mirror-verify.yaml that checks a signature (no
                 `unsigned: true`): a package that matches none of them is reviewed
  positive list  the repos of an `unsigned: true` rule whose glob overlaps a later verifying glob (some repository matches both); the first
                 matching rule applies in mirror-verify.yaml, so those are not checked, but the negated list would let them through

A glob is written the way Renovate reads it: a trailing `/*` is `/**` (fnmatch's `*` also crosses `/`, Renovate's does not).

Usage: check_renovate_verified_images.py [renovate.json5 [mirror-verify.yaml]]    Needs PyYAML.
"""
import json
import functools
import sys
from pathlib import Path

import yaml

OWN_IMAGES = "ghcr.io/casperthygesen/**"


def strip_json5(text: str) -> str:
    """JSON text of a json5 document: // and /* */ comments and trailing commas removed, strings left alone."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "\"'":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            if c in "]}":
                k = len(out) - 1
                while k >= 0 and out[k].isspace():
                    k -= 1
                if k >= 0 and out[k] == ",":
                    del out[k]
            out.append(c)
            i += 1
    return "".join(out)


def load_renovate(path: str) -> dict:
    return json.loads(strip_json5(Path(path).read_text()))


def renovate_glob(pattern: str) -> str:
    return pattern[:-1] + "**" if pattern.endswith("/*") else pattern


def globs_overlap(a: str, b: str) -> bool:
    """True if some repository name matches both globs (`*` matches any characters, also `/`, like fnmatch)."""

    @functools.lru_cache(maxsize=None)
    def meet(i: int, j: int) -> bool:
        if i == len(a) and j == len(b):
            return True
        if i < len(a) and a[i] == "*" and (meet(i + 1, j) or (j < len(b) and meet(i, j + 1))):
            return True
        if j < len(b) and b[j] == "*" and (meet(i, j + 1) or (i < len(a) and meet(i + 1, j))):
            return True
        return i < len(a) and j < len(b) and a[i] != "*" and b[j] != "*" and a[i] == b[j] and meet(i + 1, j + 1)

    return meet(0, 0)


def repos(rule: dict) -> list[str]:
    return [rule["repos"]] if isinstance(rule["repos"], str) else rule["repos"]


def expected_lists(verify_rules: list[dict]) -> tuple[set[str], set[str]]:
    """(the negated list, the positive list) that mirror-verify.yaml calls for."""
    negated = {"!" + OWN_IMAGES}
    shadowed: set[str] = set()
    for i, rule in enumerate(verify_rules):
        if not rule.get("unsigned"):
            negated.update("!" + renovate_glob(p) for p in repos(rule))
            continue
        later = [g for r in verify_rules[i + 1 :] if not r.get("unsigned") for g in repos(r)]
        shadowed.update(renovate_glob(p) for p in repos(rule) if any(globs_overlap(renovate_glob(p), renovate_glob(g)) for g in later))
    return negated, shadowed


def docker_patch_rules(package_rules: list[dict]) -> tuple[list[dict], list[dict]]:
    """The docker patch rules with automerge false: (those with only negated names, those with only positive names)."""
    negated, positive = [], []
    for rule in package_rules:
        if rule.get("matchDatasources") != ["docker"] or rule.get("matchUpdateTypes") != ["patch"] or rule.get("automerge") is not False:
            continue
        names = rule.get("matchPackageNames") or []
        if names and all(n.startswith("!") for n in names):
            negated.append(rule)
        elif names and not any(n.startswith("!") for n in names):
            positive.append(rule)
    return negated, positive


def compare(label: str, actual: set[str], expected: set[str]) -> list[str]:
    errors = [f"{label}: missing {sorted(expected - actual)}"] if expected - actual else []
    return errors + ([f"{label}: not called for by mirror-verify.yaml: {sorted(actual - expected)}"] if actual - expected else [])


def check(renovate: dict, verify: dict) -> list[str]:
    negated_rules, positive_rules = docker_patch_rules(renovate.get("packageRules", []))
    if len(negated_rules) != 1 or len(positive_rules) != 1:
        return [
            "renovate.json5 needs exactly one docker patch rule with automerge false and only negated matchPackageNames "
            f"(found {len(negated_rules)}) and exactly one with only positive ones (found {len(positive_rules)})"
        ]
    negated, shadowed = expected_lists(verify["rules"])
    return compare("negated list", set(negated_rules[0]["matchPackageNames"]), negated) + compare(
        "list of unchecked repositories under a verifying glob", set(positive_rules[0]["matchPackageNames"]), shadowed
    )


def main() -> int:
    renovate_path = sys.argv[1] if len(sys.argv) > 1 else ".github/renovate.json5"
    verify_path = sys.argv[2] if len(sys.argv) > 2 else ".github/mirror/mirror-verify.yaml"
    errors = check(load_renovate(renovate_path), yaml.safe_load(Path(verify_path).read_text()))
    for error in errors:
        print(f"{renovate_path}: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
