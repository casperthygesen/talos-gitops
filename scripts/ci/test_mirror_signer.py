import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "k8s/infra/registry-system/mirror-signer"))
import signer  # noqa: E402

IMAGES = """\
ghcr.io:
  images:
    a/b:
      - "1.0"
      - "sha256:abc"
"""
ZOT_MANIFEST, UP_MANIFEST = b"zot manifest", b"upstream manifest"


def digest(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def fake_run(calls, answers):
    """answers: command prefix -> (exit code, stdout bytes); the first prefix that matches wins."""
    def run(cmd, env=None):
        calls.append(cmd)
        for prefix, (code, out) in answers.items():
            if " ".join(cmd).startswith(prefix):
                return mock.Mock(returncode=code, stdout=out, stderr=out)
        return mock.Mock(returncode=1, stdout=b"", stderr=b"")
    return run


class SignerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        lists = Path(tmp.name)
        for name in signer.LIST_FILES:
            (lists / name).write_text(IMAGES if name == "mirrored-images.yaml" else "{}\n")
        (lists / "mirror-verify.yaml").write_text("rules: []\n")
        self.signer = signer.Signer({"ZOT": "zot:5000", "LISTS_DIR": tmp.name})
        self.lists = lists

    def handle(self, answers, ref="ghcr.io/a/b:1.0"):
        calls = []
        with mock.patch.object(signer, "run", fake_run(calls, answers)):
            return self.signer.handle(ref), calls

    def signs(self, calls):
        return any(c[:2] == ["cosign", "sign"] for c in calls)

    def test_entries(self):
        self.assertEqual(signer.entries(self.lists), ["ghcr.io/a/b:1.0", "ghcr.io/a/b@sha256:abc"])

    def test_not_in_zot(self):
        self.assertEqual(self.handle({})[0], "not in zot")

    def test_digest_mismatch_is_refused(self):
        result, calls = self.handle({"skopeo inspect --raw docker://zot:5000/": (0, ZOT_MANIFEST), "skopeo inspect --raw docker://ghcr.io/": (0, UP_MANIFEST)})
        self.assertIn(f"upstream is {digest(UP_MANIFEST)}", result)
        self.assertFalse(self.signs(calls))

    def test_already_signed(self):
        result, calls = self.handle({"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")})
        self.assertEqual(result, "signed")
        self.assertFalse(self.signs(calls))

    def test_signs_the_zot_digest(self):
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign sign": (0, b""), "cosign attest": (0, b"")}
        with mock.patch.object(signer, "upstream_verified", return_value=(True, "no-rule")):
            result, calls = self.handle(answers)
        self.assertEqual(result, "newly signed")
        sign = next(c for c in calls if c[:2] == ["cosign", "sign"])
        self.assertEqual(sign[-1], f"zot:5000/ghcr.io/a/b@{digest(ZOT_MANIFEST)}")
        self.assertIn("upstream-verified=no-rule", sign)

    def test_failed_upstream_check_is_not_signed(self):
        with mock.patch.object(signer, "upstream_verified", return_value=(False, "failed")):
            result, calls = self.handle({"skopeo": (0, ZOT_MANIFEST)})
        self.assertIn("upstream signature check failed", result)
        self.assertFalse(self.signs(calls))

    def test_verified_digest_is_not_checked_again(self):
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")}
        self.handle(answers)
        result, calls = self.handle(answers)
        self.assertEqual(result, "signed")
        self.assertEqual([c[0] for c in calls], ["skopeo"])

    def test_verified_digest_is_checked_again_after_the_ttl(self):
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")}
        self.handle(answers)
        with mock.patch.object(signer.time, "time", return_value=signer.time.time() + signer.VERIFIED_TTL + 1):
            _, calls = self.handle(answers)
        self.assertTrue(any(c[0] == "cosign" for c in calls))

    def test_digest_entry_skips_the_upstream_lookup(self):
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")}
        result, _ = self.handle(answers, "ghcr.io/a/b@sha256:abc")
        self.assertIn("zot holds", result)


if __name__ == "__main__":
    unittest.main()
