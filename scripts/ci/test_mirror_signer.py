import hashlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "k8s/infra/registry-system/mirror-signer"))

import signer  # noqa: E402

ZOT_MANIFEST, UP_MANIFEST = b"zot manifest", b"upstream manifest"
LISTS = 'ghcr.io:\n  images:\n    a/b:\n      - "1.0"\n'


def digest(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


class SignerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lists = Path(tmp.name)
        for name in signer.LIST_FILES:
            (self.lists / name).write_text(LISTS if name == "mirrored-images.yaml" else "{}\n")
        self.signer = signer.Signer({"ZOT": "zot:5000", "LISTS_DIR": str(self.lists), "HEALTH_FILE": str(self.lists / "beat"),
                                     "ZOT_CLIENT_CERT": "/c/tls.crt", "ZOT_CLIENT_KEY": "/c/tls.key"})
        self.calls = []

    def check(self, answers, upstream=(True, "no-rule")):
        """(status, fields) of ghcr.io/a/b:1.0; answers: command prefix -> (exit code, stdout), the first match wins, anything else fails."""
        def run(cmd, env=None):
            self.calls.append(cmd)
            for prefix, (code, out) in answers.items():
                if " ".join(cmd).startswith(prefix):
                    return mock.Mock(returncode=code, stdout=out, stderr=out)
            return mock.Mock(returncode=1, stdout=b"", stderr=b"")
        with mock.patch.object(signer, "run", run), mock.patch.object(signer, "upstream_verified", return_value=upstream):
            return self.signer.check("ghcr.io/a/b:1.0")

    def commands(self, verb):
        return [c for c in self.calls if c[:2] == ["cosign", verb]]

    def test_not_in_zot(self):
        self.assertEqual(self.check({})[0], "not_in_zot")

    def test_a_digest_that_differs_from_upstream_is_refused(self):
        status, fields = self.check({"skopeo inspect --raw docker://zot:5000/": (0, ZOT_MANIFEST), "skopeo": (0, UP_MANIFEST)})
        self.assertEqual((status, fields["upstream_digest"]), ("refused", digest(UP_MANIFEST)))
        self.assertEqual(self.commands("sign"), [])

    def test_a_signed_copy_is_left_alone_and_cached(self):
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")}
        self.assertEqual(self.check(answers)[0], "signed")
        self.calls.clear()
        self.assertEqual(self.check(answers), ("signed", {"digest": digest(ZOT_MANIFEST), "cached": "true"}))
        self.assertEqual([c[0] for c in self.calls], ["skopeo"])

    def test_the_cache_is_per_repository(self):
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")}
        self.check(answers)
        self.calls.clear()
        with mock.patch.object(signer, "run", lambda cmd, env=None: self.calls.append(cmd) or mock.Mock(returncode=0, stdout=ZOT_MANIFEST, stderr=b"")):
            self.assertNotIn("cached", self.signer.check("ghcr.io/other/b:1.0")[1])  # same digest, another repository: its own signature

    def test_only_what_is_missing_is_written_with_the_client_certificate(self):
        status, fields = self.check({"skopeo": (0, ZOT_MANIFEST), "cosign verify-attestation": (0, b""), "cosign sign": (0, b"")})
        self.assertEqual((status, fields["missing"]), ("wrote", "signature"))
        [sign] = self.commands("sign")
        self.assertEqual(sign[-1], f"zot:5000/ghcr.io/a/b@{digest(ZOT_MANIFEST)}")
        self.assertIn("upstream-verified=no-rule", sign)
        self.assertEqual(sign[sign.index("--registry-client-cert") + 1], "/c/tls.crt")
        self.assertEqual(self.commands("attest"), [])

    def test_a_failed_upstream_check_signs_nothing(self):
        status, _ = self.check({"skopeo": (0, ZOT_MANIFEST)}, upstream=(False, "failed"))
        self.assertEqual(status, "refused")
        self.assertEqual(self.commands("sign") + self.commands("attest"), [])

    def test_a_failed_signature_is_an_error(self):
        status, fields = self.check({"skopeo": (0, ZOT_MANIFEST)})
        self.assertEqual(status, "error")
        self.assertIn("cosign sign", fields["reason"])

    def test_dry_run_signs_nothing(self):
        self.signer.dry = True
        self.assertEqual(self.check({"skopeo": (0, ZOT_MANIFEST)})[0], "would_sign")
        self.assertEqual(self.commands("sign"), [])

    def test_a_cycle_logs_every_entry_at_its_level_and_survives_a_crash(self):
        with mock.patch.object(self.signer, "check", side_effect=RuntimeError("boom")), self.assertLogs("signer", "DEBUG") as logs:
            counts = self.signer.cycle()
        self.assertEqual(counts, {"error": 1})
        self.assertIn(("ERROR", 'event=image reg=ghcr.io image=a/b:1.0 status=error reason=boom'),
                      [(r.levelname, r.getMessage().rsplit(" secs=", 1)[0]) for r in logs.records])

    def test_a_value_with_spaces_or_newlines_stays_in_its_field(self):
        self.assertEqual(signer.logfmt(a="x", b="two words", c="line\nforged=1", d=""), 'a=x b="two words" c="line\\nforged=1" d=""')


if __name__ == "__main__":
    unittest.main()
