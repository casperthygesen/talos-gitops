import json
import unittest
from pathlib import Path

import yaml

from check_renovate_verified_images import (
    OWN_IMAGES,
    check,
    expected_lists,
    globs_overlap,
    load_renovate,
    renovate_glob,
    strip_json5,
)

ROOT = Path(__file__).resolve().parents[2]

VERIFY = [
    {"repos": "quay.io/cilium/hubble-ui*", "unsigned": True},
    {"repos": "quay.io/cilium/*", "github": "cilium/cilium", "workflow": "x.yaml"},
    {"repos": ["registry.k8s.io/kube-proxy", "registry.k8s.io/kube-scheduler"], "key": "k.pub", "enforce": False},
    {"repos": "mirror.gcr.io/library/docker", "unsigned": True},
]


def renovate(negated, positive):
    rule = {"matchDatasources": ["docker"], "matchUpdateTypes": ["patch"], "automerge": False}
    return {"packageRules": [{**rule, "matchPackageNames": negated}, {**rule, "matchPackageNames": positive}]}


class StripJson5Tests(unittest.TestCase):
    def parse(self, text):
        return json.loads(strip_json5(text))

    def test_line_and_block_comments_are_removed(self):
        self.assertEqual(self.parse('{\n  // a "comment"\n  "a": 1, /* b */ "b": 2\n}'), {"a": 1, "b": 2})

    def test_comment_markers_inside_strings_are_kept(self):
        self.assertEqual(self.parse('{"url": "https://example.com/a", "b": "/* x */"}'), {"url": "https://example.com/a", "b": "/* x */"})

    def test_escaped_quote_does_not_end_the_string(self):
        self.assertEqual(self.parse(r'{"a": "say \"// hi\"", // c' + "\n" + '"b": 1}'), {"a": 'say "// hi"', "b": 1})

    def test_trailing_commas_are_removed_but_not_inside_strings(self):
        self.assertEqual(self.parse('{"a": [1, 2,], "b": "x,]",}'), {"a": [1, 2], "b": "x,]"})

    def test_single_quoted_string_keeps_comment_markers(self):
        self.assertEqual(strip_json5("{'a': '//' // c\n}"), "{'a': '//' \n}")


class ExpectedListsTests(unittest.TestCase):
    def test_glob_ending_in_slash_star_is_written_for_renovate(self):
        self.assertEqual(renovate_glob("quay.io/cilium/*"), "quay.io/cilium/**")
        self.assertEqual(renovate_glob("quay.io/jetstack/cert-manager-*"), "quay.io/jetstack/cert-manager-*")
        self.assertEqual(renovate_glob("registry.k8s.io/kube-proxy"), "registry.k8s.io/kube-proxy")

    def test_verifying_rules_are_negated_and_own_images_are_always_listed(self):
        negated, _ = expected_lists(VERIFY)
        self.assertEqual(
            negated,
            {"!" + OWN_IMAGES, "!quay.io/cilium/**", "!registry.k8s.io/kube-proxy", "!registry.k8s.io/kube-scheduler"},
        )

    def test_unsigned_rule_is_listed_only_when_a_later_verifying_glob_matches_it(self):
        _, shadowed = expected_lists(VERIFY)
        self.assertEqual(shadowed, {"quay.io/cilium/hubble-ui*"})

    def test_two_globs_that_share_a_repository_overlap(self):
        # ghcr.io/example/component-controller matches both
        self.assertTrue(globs_overlap("ghcr.io/example/component-*", "ghcr.io/example/*-controller"))
        self.assertTrue(globs_overlap("quay.io/cilium/hubble-ui*", "quay.io/cilium/*"))
        self.assertTrue(globs_overlap("a/b", "a/*"))
        self.assertTrue(globs_overlap("*", "x"))

    def test_disjoint_globs_do_not_overlap(self):
        self.assertFalse(globs_overlap("ghcr.io/example/component-*", "ghcr.io/example/other-*"))
        self.assertFalse(globs_overlap("ghcr.io/a/*-x", "ghcr.io/a/*-y"))
        self.assertFalse(globs_overlap("quay.io/a", "ghcr.io/*"))
        self.assertFalse(globs_overlap("abc", "abd"))

    def test_unsigned_glob_overlapping_a_later_verifying_glob_is_listed(self):
        rules = [
            {"repos": "ghcr.io/example/component-*", "unsigned": True},
            {"repos": "ghcr.io/example/*-controller", "github": "example/x", "workflow": "w.yaml"},
        ]
        _, shadowed = expected_lists(rules)
        self.assertEqual(shadowed, {"ghcr.io/example/component-*"})

    def test_verifying_rule_before_an_unsigned_one_does_not_shadow_it(self):
        _, shadowed = expected_lists([VERIFY[1], VERIFY[0]])
        self.assertEqual(shadowed, set())


class CheckTests(unittest.TestCase):
    NEGATED = ["!" + OWN_IMAGES, "!quay.io/cilium/**", "!registry.k8s.io/kube-proxy", "!registry.k8s.io/kube-scheduler"]

    def test_matching_lists_pass(self):
        self.assertEqual(check(renovate(self.NEGATED, ["quay.io/cilium/hubble-ui*"]), {"rules": VERIFY}), [])

    def test_verifying_rule_missing_from_renovate_fails(self):
        errors = check(renovate(self.NEGATED[:-1], ["quay.io/cilium/hubble-ui*"]), {"rules": VERIFY})
        self.assertEqual(len(errors), 1)
        self.assertIn("!registry.k8s.io/kube-scheduler", errors[0])

    def test_unverified_repo_in_renovate_fails(self):
        errors = check(renovate(self.NEGATED + ["!mirror.gcr.io/library/docker"], ["quay.io/cilium/hubble-ui*"]), {"rules": VERIFY})
        self.assertEqual(len(errors), 1)
        self.assertIn("!mirror.gcr.io/library/docker", errors[0])

    def test_unchecked_repo_under_a_verifying_glob_must_be_in_the_positive_list(self):
        self.assertEqual(len(check(renovate(self.NEGATED, []), {"rules": VERIFY})), 1)

    def test_missing_rule_fails(self):
        self.assertEqual(len(check({"packageRules": []}, {"rules": VERIFY})), 1)


class RepositoryFilesTests(unittest.TestCase):
    def test_renovate_lists_match_mirror_verify(self):
        verify = yaml.safe_load((ROOT / ".github/mirror/mirror-verify.yaml").read_text())
        self.assertEqual(check(load_renovate(str(ROOT / ".github/renovate.json5")), verify), [])


if __name__ == "__main__":
    unittest.main()
