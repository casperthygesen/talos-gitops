import hashlib
import sys
import tempfile
import threading
import time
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

    def test_signature_is_written_with_the_client_certificate(self):
        self.signer.registry_auth = ["--registry-client-cert", "/c/tls.crt", "--registry-client-key", "/c/tls.key"]
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign sign": (0, b""), "cosign attest": (0, b"")}
        with mock.patch.object(signer, "upstream_verified", return_value=(True, "no-rule")):
            _, calls = self.handle(answers)
        for verb in ("sign", "attest"):
            call = next(c for c in calls if c[:2] == ["cosign", verb])
            self.assertEqual(call[call.index("--registry-client-cert") + 1], "/c/tls.crt")
        verify = next(c for c in calls if c[:2] == ["cosign", "verify"])
        self.assertNotIn("--registry-client-cert", verify)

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

    def test_cycle_overlaps_registries_and_limits_each_one_to_the_workers(self):
        (self.lists / "mirrored-images.yaml").write_text(IMAGES + 'quay.io:\n  images:\n    c/d:\n      - "2.0"\n      - "3.0"\n      - "4.0"\n')
        self.signer.workers = 2
        answers = {"ghcr.io/a/b:1.0": "signed", "ghcr.io/a/b@sha256:abc": "newly signed",
                   "quay.io/c/d:2.0": "not in zot", "quay.io/c/d:3.0": "zot holds x", "quay.io/c/d:4.0": "signed"}
        first = {"ghcr.io/a/b:1.0", "ghcr.io/a/b@sha256:abc", "quay.io/c/d:2.0", "quay.io/c/d:3.0"}
        all_waiting = threading.Barrier(4, timeout=5)  # only passes if two entries of each registry run at the same time
        lock = threading.Lock()
        active, most = {}, {}

        def handle(ref):
            registry = ref.split("/")[0]
            with lock:
                active[registry] = active.get(registry, 0) + 1
                most[registry] = max(most.get(registry, 0), active[registry])
            try:
                if ref in first:
                    all_waiting.wait()
                time.sleep(0.01)
                return answers[ref]
            finally:
                with lock:
                    active[registry] -= 1

        with mock.patch.object(self.signer, "handle", side_effect=handle):
            counts = self.signer.cycle()
        self.assertEqual(counts, {"signed": 2, "newly signed": 1, "not in zot": 1, "refused": 1})
        self.assertEqual(most, {"ghcr.io": 2, "quay.io": 2})

    def test_a_raising_entry_is_refused_and_the_cycle_goes_on(self):
        with mock.patch.object(self.signer, "handle", side_effect=[RuntimeError("boom"), "signed"]):
            counts = self.signer.cycle()
        self.assertEqual(counts, {"refused": 1, "signed": 1})

    def test_every_entry_updates_the_health_file(self):
        health = self.lists / "health"
        self.signer.health = health
        with mock.patch.object(self.signer, "handle", return_value="signed"):
            self.signer.cycle_entries(["ghcr.io/a/b:1.0"])
        self.assertTrue(health.read_text().isdigit())

    def test_progress_is_logged_per_registry(self):
        refs = [f"ghcr.io/a/b:{n}" for n in range(signer.PROGRESS_EVERY + 1)]
        with mock.patch.object(self.signer, "handle", return_value="signed"), self.assertLogs("signer", "INFO") as logs:
            self.signer.cycle_entries(refs)
        self.assertEqual(len(logs.output), 2)
        self.assertIn(f"ghcr.io: {signer.PROGRESS_EVERY} of {len(refs)} entries done", logs.output[0])
        self.assertIn(f"ghcr.io: {len(refs)} of {len(refs)} entries done", logs.output[1])

    def test_digest_entry_skips_the_upstream_lookup(self):
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")}
        result, _ = self.handle(answers, "ghcr.io/a/b@sha256:abc")
        self.assertIn("zot holds", result)


if __name__ == "__main__":
    unittest.main()
