import tempfile
import unittest
from pathlib import Path
from unittest import mock

import signer

IMAGES = """\
ghcr.io:
  images:
    a/b:
      - "1.0"
      - "sha256:abc"
"""


def fake_run(calls, answers):
    def run(cmd, env=None):
        calls.append(cmd)
        for prefix, (code, out) in answers.items():
            if " ".join(cmd).startswith(prefix):
                return mock.Mock(returncode=code, stdout=out, stderr=out)
        return mock.Mock(returncode=1, stdout="", stderr="")
    return run


class SignerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        lists = Path(self.dir.name)
        for name in signer.LIST_FILES:
            (lists / name).write_text(IMAGES if name == "mirrored-images.yaml" else "{}\n")
        (lists / "mirror-verify.yaml").write_text("rules: []\n")
        self.signer = signer.Signer({"ZOT": "zot:5000", "LISTS_DIR": self.dir.name})

    def test_entries(self):
        self.assertEqual(signer.entries(Path(self.dir.name)), ["ghcr.io/a/b:1.0", "ghcr.io/a/b@sha256:abc"])

    def handle(self, answers, ref="ghcr.io/a/b:1.0"):
        calls = []
        with mock.patch.object(signer, "run", fake_run(calls, answers)):
            return self.signer.handle(ref), calls

    def test_not_in_zot(self):
        result, _ = self.handle({})
        self.assertEqual(result, "not in zot")

    def test_digest_mismatch_is_refused(self):
        result, calls = self.handle({"crane digest zot:5000/": (0, "sha256:1\n"), "crane digest ghcr.io/": (0, "sha256:2\n")})
        self.assertIn("upstream is sha256:2", result)
        self.assertFalse(any(c[:2] == ["cosign", "sign"] for c in calls))

    def test_already_signed(self):
        result, calls = self.handle({"crane digest": (0, "sha256:1\n"), "cosign verify": (0, "")})
        self.assertEqual(result, "signed")
        self.assertFalse(any(c[:2] == ["cosign", "sign"] for c in calls))

    def test_signs_the_zot_digest(self):
        answers = {"crane digest": (0, "sha256:1\n"), "cosign sign": (0, ""), "cosign attest": (0, "")}
        with mock.patch.object(signer, "upstream_verified", return_value=(True, "no-rule")):
            result, calls = self.handle(answers)
        self.assertEqual(result, "newly signed")
        sign = next(c for c in calls if c[:2] == ["cosign", "sign"])
        self.assertEqual(sign[-1], "zot:5000/ghcr.io/a/b@sha256:1")
        self.assertIn("upstream-verified=no-rule", sign)

    def test_failed_upstream_check_is_not_signed(self):
        with mock.patch.object(signer, "upstream_verified", return_value=(False, "failed")):
            result, calls = self.handle({"crane digest": (0, "sha256:1\n")})
        self.assertIn("upstream signature check failed", result)
        self.assertFalse(any(c[:2] == ["cosign", "sign"] for c in calls))


if __name__ == "__main__":
    unittest.main()
