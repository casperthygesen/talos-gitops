import tempfile
import unittest
from pathlib import Path

import pinned_digests
import upstream_verify

RULES = [
    {"repos": ["registry.k8s.io/kube-apiserver", "quay.io/cilium/*"], "enforce": True, "certificate-identity": "id", "certificate-oidc-issuer": "iss"},
    {"repos": ["quay.io/*"], "key": "cosign.pub"},
]


class PinnedDigestsTests(unittest.TestCase):
    def test_digests_are_grouped_by_mirror_key(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.yaml").write_text("image: quay.io/x/y:v1@sha256:" + "a" * 64 + "\n")
            (Path(d) / "b.yaml").write_text("image: quay.io/x/y:v1@sha256:" + "b" * 64 + "\n")
            (Path(d) / "c.yaml").write_text("image: quay.io/x/z:v2\n")
            found = pinned_digests.pins(d)
        self.assertEqual(found, {"quay.io/x/y:v1": {"sha256:" + "a" * 64, "sha256:" + "b" * 64}})

    def test_docker_hub_name_is_normalised(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.yaml").write_text("image: grafana/grafana:1.2@sha256:" + "a" * 64 + "\n")
            self.assertIn("docker.io/grafana/grafana:1.2", pinned_digests.pins(d))


class UpstreamVerifyTests(unittest.TestCase):
    def test_first_matching_rule_wins(self):
        self.assertIs(upstream_verify.find_rule(RULES, "quay.io/cilium/cilium"), RULES[0])
        self.assertIs(upstream_verify.find_rule(RULES, "quay.io/jetstack/trust-manager"), RULES[1])

    def test_exact_entries_do_not_match_prefixes(self):
        self.assertIsNone(upstream_verify.find_rule(RULES, "registry.k8s.io/kube-apiserver-amd64"))
        self.assertIsNone(upstream_verify.find_rule(RULES, "ghcr.io/x/y"))

    def test_wildcard_needs_a_path_below_it(self):
        self.assertIsNone(upstream_verify.find_rule([{"repos": ["quay.io/cilium/*"]}], "quay.io/cilium"))

    def test_cosign_arguments(self):
        self.assertEqual(
            upstream_verify.cosign_args(RULES[0], "r@d"),
            ["cosign", "verify", "--certificate-identity", "id", "--certificate-oidc-issuer", "iss", "r@d"],
        )

    def test_unknown_key_is_rejected(self):
        with self.assertRaises(ValueError):
            upstream_verify.cosign_args({"repos": ["a/b"], "certificate-idenity": "x"}, "r@d")


if __name__ == "__main__":
    unittest.main()
