import base64
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import upstream_verify as uv

ROOT = Path(__file__).resolve().parents[2]
RULES_FILE = ROOT / ".github/mirror/mirror-verify.yaml"
LISTS = [ROOT / ".github/mirror" / name for name in ("mirrored-images.yaml", "mirrored-images-talos.yaml", "mirrored-helmcharts.yaml")]

DIGEST = "sha256:" + "a" * 64


def envelope(predicate_type: str, predicate: dict) -> str:
    """One line of `cosign verify-attestation` output: a DSSE envelope around an in-toto statement. The statements are synthetic."""
    statement = {"_type": "https://in-toto.io/Statement/v0.1", "predicateType": predicate_type, "subject": [], "predicate": predicate}
    return json.dumps({"payloadType": "application/vnd.in-toto+json", "payload": base64.b64encode(json.dumps(statement).encode()).decode(), "signatures": []})


V1 = "https://slsa.dev/provenance/v1"
V02 = "https://slsa.dev/provenance/v0.2"


def v1(workflow_repo: str | None, deps: list[str]) -> dict:
    external = {"workflow": {"repository": workflow_repo}} if workflow_repo else {}
    return {"buildDefinition": {"externalParameters": external, "resolvedDependencies": [{"uri": uri} for uri in deps]}}


def v02(config_uri: str | None, materials: list[str]) -> dict:
    invocation = {"configSource": {"uri": config_uri}} if config_uri else {}
    return {"invocation": invocation, "materials": [{"uri": uri} for uri in materials]}


class FindRuleTests(unittest.TestCase):
    RULES = [
        {"repos": "quay.io/cilium/hubble-ui*", "unsigned": True},
        {"repos": ["ghcr.io/a/b", "ghcr.io/c/*"], "github": "a/b", "workflow": "w.yaml"},
        {"repos": "ghcr.io/*", "unsigned": True},
    ]

    def test_first_matching_rule_wins(self):
        self.assertIs(uv.find_rule(self.RULES, "ghcr.io/c/d/e"), self.RULES[1])
        self.assertIs(uv.find_rule(self.RULES, "ghcr.io/x/y"), self.RULES[2])

    def test_glob_and_list(self):
        self.assertIs(uv.find_rule(self.RULES, "quay.io/cilium/hubble-ui-backend"), self.RULES[0])
        self.assertIs(uv.find_rule(self.RULES, "ghcr.io/a/b"), self.RULES[1])

    def test_no_match(self):
        self.assertIsNone(uv.find_rule(self.RULES, "quay.io/other/image"))


class MainTests(unittest.TestCase):
    def run_main(self, rules: list[dict], repo: str = "ghcr.io/a/b", cosign: list | None = None) -> tuple[int, dict, mock.Mock]:
        with tempfile.TemporaryDirectory() as tmp:
            rules_file, out = Path(tmp, "rules.yaml"), Path(tmp, "out")
            import yaml

            rules_file.write_text(yaml.safe_dump({"rules": rules}))
            results = [subprocess.CompletedProcess([], code, stdout, stderr) for code, stdout, stderr in (cosign or [])]
            with (
                mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(out)}),
                mock.patch("sys.argv", ["upstream_verify.py", repo, DIGEST, str(rules_file)]),
                mock.patch("subprocess.run", side_effect=results) as run,
            ):
                code = uv.main()
            fields = dict(line.split("=", 1) for line in out.read_text().splitlines())
            return code, fields, run

    def test_no_rule_fails(self):
        code, fields, run = self.run_main([{"repos": "ghcr.io/other", "unsigned": True}])
        self.assertEqual(code, 1)
        self.assertEqual(fields["status"], "none")
        run.assert_not_called()

    def test_unsigned_rule_passes_without_cosign(self):
        code, fields, run = self.run_main([{"repos": "ghcr.io/a/*", "unsigned": True}])
        self.assertEqual((code, fields["status"]), (0, "unsigned"))
        run.assert_not_called()

    RULE = {"repos": "ghcr.io/a/b", "github": "a/b", "workflow": "w.yaml"}

    def test_verified(self):
        code, fields, _ = self.run_main([self.RULE], cosign=[(0, "", "")])
        self.assertEqual((code, fields["status"], fields["rule"]), (0, "verified", "a/b w.yaml"))

    def test_failed_signature_fails_unless_not_enforced(self):
        code, fields, _ = self.run_main([self.RULE], cosign=[(1, "", "no signatures found")])
        self.assertEqual((code, fields["status"]), (1, "failed"))
        code, fields, _ = self.run_main([{**self.RULE, "enforce": False}], cosign=[(1, "", "no signatures found")])
        self.assertEqual((code, fields["status"]), (0, "failed"))

    PROVENANCE = {**RULE, "provenance": {"type": "slsaprovenance1", "repo": "a/b"}}

    def test_provenance_checked_after_the_signature(self):
        good = envelope(V1, v1("https://github.com/a/b", []))
        code, fields, run = self.run_main([self.PROVENANCE], cosign=[(0, "", ""), (0, good, "")])
        self.assertEqual((code, fields["status"]), (0, "verified"))
        self.assertEqual(run.call_args_list[0].args[0][:2], ["cosign", "verify"])
        self.assertEqual(run.call_args_list[1].args[0][:4], ["cosign", "verify-attestation", "--type", "slsaprovenance1"])

    def test_provenance_of_another_repository_fails(self):
        other = envelope(V1, v1("https://github.com/x/y", []))
        code, fields, _ = self.run_main([self.PROVENANCE], cosign=[(0, "", ""), (0, other, "")])
        self.assertEqual((code, fields["status"]), (1, "failed"))
        code, _, _ = self.run_main([{**self.PROVENANCE, "enforce": False}], cosign=[(0, "", ""), (0, other, "")])
        self.assertEqual(code, 0)

    def test_attestation_that_does_not_verify_fails(self):
        code, fields, _ = self.run_main([self.PROVENANCE], cosign=[(0, "", ""), (1, "", "no matching attestations")])
        self.assertEqual((code, fields["status"]), (1, "failed"))

    def test_attestation_only_skips_the_image_signature(self):
        rule = {**self.PROVENANCE, "attestation-only": True}
        code, _, run = self.run_main([rule], cosign=[(0, envelope(V1, v1("https://github.com/a/b", [])), "")])
        self.assertEqual(code, 0)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][1], "verify-attestation")


class CosignArgsTests(unittest.TestCase):
    def test_github_identity(self):
        args = uv.cosign_args({"github": "a/b", "workflow": "w.yaml"}, "ghcr.io/a/b@" + DIGEST)
        self.assertEqual(args[:2], ["cosign", "verify"])
        self.assertIn(r"^https://github\.com/a/b/\.github/workflows/w\.yaml@refs/tags/v.+$", args)
        self.assertEqual(args[-1], "ghcr.io/a/b@" + DIGEST)

    def test_attestation_type_and_same_identity_flags(self):
        rule = {"github": "a/b", "workflow": "w.yaml", "any-ref": True, "insecure-ignore-tlog": True}
        args = uv.cosign_args(rule, "r@d", "slsaprovenance1")
        self.assertEqual(args[:4], ["cosign", "verify-attestation", "--type", "slsaprovenance1"])
        self.assertEqual(args[4:], uv.cosign_args(rule, "r@d")[2:])

    def test_validation(self):
        base = {"github": "a/b", "workflow": "w.yaml"}
        for bad in (
            {"unknown": 1},
            {"provenance": "a/b"},
            {"provenance": {"type": "slsaprovenance1"}},
            {"provenance": {"type": "spdx", "repo": "a/b"}},
            {"provenance": {"type": "slsaprovenance1", "repo": "not a repo"}},
            {"provenance": {"type": "slsaprovenance1", "repo": "a/b"}, "unsigned": True},
            {"attestation-only": True},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                uv.validate({**base, **bad})
        uv.validate({**base, "provenance": {"type": "slsaprovenance", "repo": "a/b"}, "attestation-only": True})


class ProvenanceTests(unittest.TestCase):
    def test_repo_of(self):
        for uri, repo in (
            ("git+https://github.com/Kyverno/kyverno@refs/tags/v1.20.0", "kyverno/kyverno"),
            ("https://github.com/a/b", "a/b"),
            ("git+https://github.com/a/b.git@refs/heads/main", "a/b"),
            ("https://github.com/a/b/.github/workflows/w.yml@refs/tags/v1", "a/b"),
            ("git+https://gitlab.com/a/b@refs/tags/v1", None),
            (None, None),
        ):
            self.assertEqual(uv.repo_of(uri), repo, uri)

    def test_v1_workflow_repository(self):
        out = envelope(V1, v1("https://github.com/a/b", []))
        self.assertTrue(uv.provenance_matches(out, "slsaprovenance1", "a/b"))
        self.assertFalse(uv.provenance_matches(out, "slsaprovenance1", "a/c"))

    def test_v1_explicit_repository_wins_over_dependencies(self):
        out = envelope(V1, v1("https://github.com/x/y", ["git+https://github.com/a/b@refs/tags/v1"]))
        self.assertFalse(uv.provenance_matches(out, "slsaprovenance1", "a/b"))

    def test_v1_resolved_dependencies_when_no_workflow(self):
        out = envelope(V1, v1(None, ["git+https://github.com/a/b@refs/tags/v1", "pkg:npm/left-pad"]))
        self.assertTrue(uv.provenance_matches(out, "slsaprovenance1", "a/b"))

    def test_v02_config_source_and_materials(self):
        self.assertTrue(uv.provenance_matches(envelope(V02, v02("git+https://github.com/a/b@refs/tags/v1", [])), "slsaprovenance", "a/b"))
        self.assertFalse(uv.provenance_matches(envelope(V02, v02("git+https://github.com/x/y@refs/tags/v1", ["git+https://github.com/a/b"])), "slsaprovenance", "a/b"))
        self.assertTrue(uv.provenance_matches(envelope(V02, v02(None, ["git+https://github.com/a/b@refs/heads/main"])), "slsaprovenance", "a/b"))

    def test_predicate_type_must_match_the_requested_type(self):
        out = envelope(V02, v02("git+https://github.com/a/b@refs/tags/v1", []))
        self.assertFalse(uv.provenance_matches(out, "slsaprovenance1", "a/b"))

    def test_several_lines_and_noise(self):
        wrong = envelope(V1, v1("https://github.com/x/y", []))
        right = envelope(V1, v1("https://github.com/a/b", []))
        self.assertTrue(uv.provenance_matches(f"Verification for r --\nsomething\n{wrong}\n{right}\n", "slsaprovenance1", "a/b"))

    def test_garbage_is_no_match(self):
        for out in ("", "not json", "{}", '{"payload": "!!!"}', json.dumps({"payload": base64.b64encode(b"[]").decode()})):
            self.assertFalse(uv.provenance_matches(out, "slsaprovenance1", "a/b"), out)


class RepositoryRulesTests(unittest.TestCase):
    def test_rules_of_the_repository_are_valid(self):
        import yaml

        for rule in yaml.safe_load(RULES_FILE.read_text())["rules"]:
            with self.subTest(repos=rule["repos"]):
                uv.cosign_args(rule, "r@d")
                uv.validate(rule)

    def test_every_list_entry_has_a_rule(self):
        spec = importlib.util.spec_from_file_location("check_mirror_lists", Path(__file__).with_name("check-mirror-lists.py"))
        check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check)
        self.assertEqual(check.without_rule([str(path) for path in LISTS], str(RULES_FILE)), [])

    def test_every_key_of_a_rule_is_projected_into_the_signer(self):
        import yaml

        cronjob = yaml.safe_load((ROOT / "k8s/infra/registry-system/mirror-signer/cronjob.yaml").read_text())
        volumes = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"]["volumes"]
        projected = {item["path"] for volume in volumes if volume["name"] == "verify-keys" for item in volume["configMap"]["items"]}
        keys = {rule["key"] for rule in yaml.safe_load(RULES_FILE.read_text())["rules"] if "key" in rule}
        self.assertEqual(keys - projected, set())


if __name__ == "__main__":
    unittest.main()
