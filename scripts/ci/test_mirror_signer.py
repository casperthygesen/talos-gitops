import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mirror_fakes as fakes
from mirror_fakes import ZOT_MANIFEST, digest

import registry
import signer
import tasks

REF = "ghcr.io/a/b:1.0"


class TaskTest(unittest.TestCase):
    def test_a_task_survives_the_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = tasks.Task(REF, digest(ZOT_MANIFEST), "no-rule", True, False)
            self.assertTrue(tasks.write(Path(tmp), task))
            self.assertFalse(tasks.write(Path(tmp), task))
            [path] = tasks.pending(Path(tmp))
            self.assertEqual(tasks.read(path), task)

    def test_a_github_rule_status_is_accepted(self):
        tasks.Task(REF, digest(ZOT_MANIFEST), "verified:controlplaneio-fluxcd/flux-operator release.yaml", True, True)

    def test_fields_the_checker_never_writes_are_refused(self):
        good = {"ref": REF, "digest": digest(ZOT_MANIFEST), "upstream_status": "no-rule", "missing_signature": True, "missing_provenance": True}
        for change in ({"digest": "sha256:abc"}, {"ref": "a b"}, {"upstream_status": "x\ny"}, {"upstream_status": " no-rule"}, {"missing_signature": "yes"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                tasks.Task(**{**good, **change})


class SignerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lists, self.queue = Path(tmp.name) / "lists", Path(tmp.name) / "queue"
        self.lists.mkdir()
        self.queue.mkdir()
        fakes.write_lists(self.lists)
        self.signer = signer.Signer({"ZOT": "zot:5000", "LISTS_DIR": str(self.lists), "QUEUE_DIR": str(self.queue), "HEALTH_FILE": str(self.queue / "beat")})
        self.digest = digest(ZOT_MANIFEST)

    def drain(self, task, answers=None):
        """The result of one queued task, and the commands that ran."""
        calls = []
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign": (0, b"")} if answers is None else answers
        tasks.write(self.queue, task)
        with mock.patch.object(registry, "run", fakes.fake_run(calls, answers)):
            [(_, result)] = self.signer.drain()
        return result, calls

    def task(self, **change):
        return tasks.Task(**{"ref": REF, "digest": self.digest, "upstream_status": "no-rule", "missing_signature": True, "missing_provenance": True, **change})

    def test_signs_the_zot_digest_and_attests_it(self):
        result, calls = self.drain(self.task())
        self.assertEqual(result, "signed")
        sign = next(c for c in calls if c[:2] == ["cosign", "sign"])
        self.assertEqual(sign[-1], f"zot:5000/ghcr.io/a/b@{self.digest}")
        self.assertIn("upstream-verified=no-rule", sign)
        self.assertIn(f"source-digest={self.digest}", sign)
        self.assertTrue(any(c[:2] == ["cosign", "attest"] for c in calls))
        self.assertEqual(tasks.pending(self.queue), [])

    def test_only_what_is_missing_is_written(self):
        _, calls = self.drain(self.task(missing_signature=False))
        self.assertFalse(any(c[:2] == ["cosign", "sign"] for c in calls))
        self.assertTrue(any(c[:2] == ["cosign", "attest"] for c in calls))

    def test_signature_and_provenance_are_written_with_the_client_certificate(self):
        self.signer.registry_auth = ["--registry-client-cert", "/c/tls.crt", "--registry-client-key", "/c/tls.key"]
        _, calls = self.drain(self.task())
        for verb in ("sign", "attest"):
            call = next(c for c in calls if c[:2] == ["cosign", verb])
            self.assertEqual(call[call.index("--registry-client-cert") + 1], "/c/tls.crt")

    def test_an_entry_that_is_not_in_the_lists_is_refused(self):
        result, calls = self.drain(self.task(ref="ghcr.io/evil/image:1.0"))
        self.assertIn("not in the lists", result)
        self.assertFalse(any(c[0] == "cosign" for c in calls))

    def test_a_digest_zot_does_not_hold_is_refused(self):
        result, calls = self.drain(self.task(digest=digest(b"another manifest")))
        self.assertIn("zot does not hold", result)
        self.assertFalse(any(c[0] == "cosign" for c in calls))

    def test_a_malformed_task_file_is_refused_and_removed(self):
        (self.queue / "x.json").write_text(json.dumps({"ref": REF, "digest": "sha256:abc"}))
        self.assertEqual(self.signer.drain(), [("x.json", mock.ANY)])
        self.assertEqual(tasks.pending(self.queue), [])

    def test_a_failed_signature_is_reported_and_the_task_removed(self):
        result, _ = self.drain(self.task(), {"skopeo": (0, ZOT_MANIFEST)})
        self.assertIn("cosign sign failed", result)
        self.assertEqual(tasks.pending(self.queue), [])

    def test_every_task_updates_the_health_file(self):
        self.drain(self.task())
        self.assertTrue(self.signer.health.read_text().isdigit())


if __name__ == "__main__":
    unittest.main()
