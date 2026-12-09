#!/usr/bin/env python3
"""Verifies the cosign signature that an upstream image carries, as far as .github/mirror/mirror-verify.yaml says how.

Usage: upstream_verify.py <registry/repository> <digest> [<rules file>]

The first rule whose `repos` has a glob that matches the repository applies. The result goes to $GITHUB_OUTPUT as
status=verified|failed|unsigned|none (unsigned: the rule says the image has no signature; none: no rule) and rule=<identity or key>.
A repository that no rule matches fails the script (status=none): every mirrored image needs a rule. A failed check fails the script
unless the rule has `enforce: false`. A rule with `provenance` also checks the signed SLSA provenance attestation: its predicate must
name the source repository of the rule. Needs PyYAML and cosign.
"""
import base64
import fnmatch
import json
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
KEYS = {"repos", "enforce", "unsigned", "github", "workflow", "any-ref", "provenance", "attestation-only"} | set(FLAGS) | set(BOOLEAN_FLAGS)
# cosign --type: the predicate type of the attestation
PROVENANCE_TYPES = {"slsaprovenance1": "https://slsa.dev/provenance/v1", "slsaprovenance": "https://slsa.dev/provenance/v0.2"}
REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GITHUB_URI = re.compile(r"^(?:git\+)?https://github\.com/([^/@#]+/[^/@#]+?)(?:\.git)?(?:[/@#].*)?$")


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


def validate(rule: dict) -> None:
    unknown = set(rule) - KEYS
    if unknown:
        raise ValueError(f"unknown keys in a rule: {sorted(unknown)}")
    provenance = rule.get("provenance")
    if provenance is not None:
        if rule.get("unsigned"):
            raise ValueError("provenance is a check, unsigned has nothing to check")
        if not isinstance(provenance, dict) or set(provenance) != {"type", "repo"}:
            raise ValueError("provenance takes type and repo")
        if provenance["type"] not in PROVENANCE_TYPES:
            raise ValueError(f"provenance type is one of {sorted(PROVENANCE_TYPES)}")
        if not REPO_PATTERN.match(str(provenance["repo"])):
            raise ValueError("provenance repo is <owner>/<repo>")
    if rule.get("attestation-only") and provenance is None:
        raise ValueError("attestation-only needs provenance: it is the only check then")


def cosign_args(rule: dict, ref: str, attestation_type: str | None = None) -> list[str]:
    """`cosign verify`, or `cosign verify-attestation --type <attestation_type>`, with the identity flags of the rule."""
    validate(rule)
    flags = {flag: str(rule[flag]) for flag in FLAGS if flag in rule}
    if "github" in rule:
        if "certificate-identity" in flags or "certificate-identity-regexp" in flags:
            raise ValueError("github sets the identity already")
        flags["certificate-identity-regexp"] = github_identity(rule["github"], rule["workflow"], bool(rule.get("any-ref")))
        flags.setdefault("certificate-oidc-issuer", GITHUB_ISSUER)
    args = ["cosign", "verify"] if attestation_type is None else ["cosign", "verify-attestation", "--type", attestation_type]
    for flag, value in flags.items():
        args += [f"--{flag}", value]
    args += [f"--{flag}={str(bool(rule[flag])).lower()}" for flag in BOOLEAN_FLAGS if flag in rule]
    return args + [ref]


def repo_of(uri: object) -> str | None:
    """owner/repo (lower case) of a GitHub URI such as git+https://github.com/<owner>/<repo>@refs/tags/v1, else None."""
    match = GITHUB_URI.match(uri) if isinstance(uri, str) else None
    return match.group(1).lower() if match else None


def provenance_sources(predicate_type: str, predicate: dict) -> set[str]:
    """The source repositories that a provenance predicate names. SLSA v1: buildDefinition.externalParameters.workflow.repository when
    there, else the resolvedDependencies; v0.2: invocation.configSource.uri when there, else the materials. The explicit build source
    wins over the dependencies, which can list other repositories."""
    if predicate_type == PROVENANCE_TYPES["slsaprovenance1"]:
        build = predicate.get("buildDefinition") or {}
        explicit = [((build.get("externalParameters") or {}).get("workflow") or {}).get("repository")]
        listed = [dep.get("uri") for dep in build.get("resolvedDependencies") or []]
    else:
        explicit = [((predicate.get("invocation") or {}).get("configSource") or {}).get("uri")]
        listed = [material.get("uri") for material in predicate.get("materials") or []]
    uris = [uri for uri in explicit if uri] or listed
    return {repo for repo in map(repo_of, uris) if repo}


def provenance_matches(cosign_output: str, attestation_type: str, repo: str) -> bool:
    """cosign verify-attestation prints one DSSE envelope per line, its payload an in-toto statement in base64. True when a statement
    of the predicate type names `repo` as its source."""
    wanted = PROVENANCE_TYPES[attestation_type]
    for line in cosign_output.splitlines():
        if not line.strip().startswith("{"):
            continue
        try:
            envelope = json.loads(line)
            statement = json.loads(base64.b64decode(envelope["payload"]))
            if statement.get("predicateType") == wanted and repo.lower() in provenance_sources(wanted, statement.get("predicate") or {}):
                return True
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return False


def describe(rule: dict) -> str:
    if "github" in rule:
        return f"{rule['github']} {rule['workflow']}"
    return str(rule.get("certificate-identity") or rule.get("certificate-identity-regexp") or rule.get("key") or "")


def output(status: str, rule: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a") as f:
            f.write(f"status={status}\nrule={rule}\n")


def failed(rule: dict, repo: str, digest: str, what: str, detail: str) -> int:
    enforce = rule.get("enforce", True)
    print(f"::{'error' if enforce else 'warning'}::{repo}@{digest} has no upstream {what} that verifies ({describe(rule)}): {detail}")
    output("failed", describe(rule))
    return 1 if enforce else 0


def last_line(result: subprocess.CompletedProcess) -> str:
    return ((result.stderr or result.stdout).strip().splitlines() or [""])[-1]


def main() -> int:
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    repo, digest = sys.argv[1], sys.argv[2]
    rules = yaml.safe_load(Path(sys.argv[3] if len(sys.argv) == 4 else ".github/mirror/mirror-verify.yaml").read_text()).get("rules") or []
    rule = find_rule(rules, repo)
    if rule is None:
        print(f"::error::No rule for {repo} in .github/mirror/mirror-verify.yaml: add one (a signature check, or unsigned: true with the reason)")
        output("none", "")
        return 1
    validate(rule)
    if rule.get("unsigned"):
        print(f"{repo} publishes no signature (.github/mirror/mirror-verify.yaml)")
        output("unsigned", "")
        return 0
    ref = f"{repo}@{digest}"
    if not rule.get("attestation-only"):
        result = subprocess.run(cosign_args(rule, ref), capture_output=True, text=True)
        if result.returncode != 0:
            return failed(rule, repo, digest, "signature", last_line(result))
        print(f"The signature of {ref} verifies ({describe(rule)})")
    provenance = rule.get("provenance")
    if provenance:
        result = subprocess.run(cosign_args(rule, ref, provenance["type"]), capture_output=True, text=True)
        if result.returncode != 0:
            return failed(rule, repo, digest, "provenance attestation", last_line(result))
        if not provenance_matches(result.stdout, provenance["type"], provenance["repo"]):
            return failed(rule, repo, digest, "provenance", f"the {provenance['type']} predicate does not name {provenance['repo']} as its source")
        print(f"The {provenance['type']} provenance of {ref} verifies and names {provenance['repo']} as its source")
    output("verified", describe(rule))
    return 0


if __name__ == "__main__":
    sys.exit(main())
