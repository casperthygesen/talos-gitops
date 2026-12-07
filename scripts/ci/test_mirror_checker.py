import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import mirror_fakes as fakes
from mirror_fakes import IMAGES, UP_MANIFEST, ZOT_MANIFEST, digest

import checker
import registry
import tasks


class CheckerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lists, self.queue = Path(tmp.name) / "lists", Path(tmp.name) / "queue"
        self.lists.mkdir()
        self.queue.mkdir()
        fakes.write_lists(self.lists)
        self.checker = checker.Checker({"ZOT": "zot:5000", "LISTS_DIR": str(self.lists), "QUEUE_DIR": str(self.queue)})

    def handle(self, answers, ref="ghcr.io/a/b:1.0"):
        calls = []
        with mock.patch.object(registry, "run", fakes.fake_run(calls, answers)):
            return self.checker.handle(ref), calls

    def queued(self):
        return [json.loads(path.read_text()) for path in tasks.pending(self.queue)]

    def test_entries(self):
        self.assertEqual(registry.entries(self.lists), ["ghcr.io/a/b:1.0", "ghcr.io/a/b@sha256:abc"])

    def test_not_in_zot(self):
        self.assertEqual(self.handle({})[0], "not in zot")

    def test_digest_mismatch_is_refused(self):
        result, _ = self.handle({"skopeo inspect --raw docker://zot:5000/": (0, ZOT_MANIFEST), "skopeo inspect --raw docker://ghcr.io/": (0, UP_MANIFEST)})
        self.assertIn(f"upstream is {digest(UP_MANIFEST)}", result)
        self.assertEqual(self.queued(), [])

    def test_already_signed_is_not_queued(self):
        result, _ = self.handle({"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")})
        self.assertEqual(result, "signed")
        self.assertEqual(self.queued(), [])

    def test_a_missing_signature_is_queued_for_the_signer(self):
        with mock.patch.object(checker, "upstream_verified", return_value=(True, "no-rule")):
            result, _ = self.handle({"skopeo": (0, ZOT_MANIFEST), "cosign verify-attestation": (0, b"")})
        self.assertEqual(result, "queued")
        self.assertEqual(self.queued(), [{"ref": "ghcr.io/a/b:1.0", "digest": digest(ZOT_MANIFEST), "upstream_status": "no-rule",
                                          "missing_signature": True, "missing_provenance": False}])

    def test_a_task_that_is_already_waiting_is_not_written_again(self):
        answers = {"skopeo": (0, ZOT_MANIFEST)}
        with mock.patch.object(checker, "upstream_verified", return_value=(True, "no-rule")):
            self.handle(answers)
            self.handle(answers)
        self.assertEqual(len(self.queued()), 1)

    def test_failed_upstream_check_is_not_queued(self):
        with mock.patch.object(checker, "upstream_verified", return_value=(False, "failed")):
            result, _ = self.handle({"skopeo": (0, ZOT_MANIFEST)})
        self.assertIn("upstream signature check failed", result)
        self.assertEqual(self.queued(), [])

    def test_dry_run_queues_nothing(self):
        self.checker.dry = True
        with mock.patch.object(checker, "upstream_verified", return_value=(True, "no-rule")):
            result, _ = self.handle({"skopeo": (0, ZOT_MANIFEST)})
        self.assertEqual(result, "would sign")
        self.assertEqual(self.queued(), [])

    def test_verified_digest_is_not_checked_again(self):
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")}
        self.handle(answers)
        result, calls = self.handle(answers)
        self.assertEqual(result, "signed")
        self.assertEqual([c[0] for c in calls], ["skopeo"])

    def test_digest_entry_skips_the_upstream_lookup(self):
        result, calls = self.handle({"skopeo": (0, ZOT_MANIFEST)}, "ghcr.io/a/b@sha256:abc")
        self.assertIn("zot holds", result)  # the pinned digest is compared with zot's
        self.assertEqual([c[0] for c in calls], ["skopeo"])

    def test_cycle_overlaps_registries_and_limits_each_one_to_the_workers(self):
        (self.lists / "mirrored-images.yaml").write_text(IMAGES + 'quay.io:\n  images:\n    c/d:\n      - "2.0"\n      - "3.0"\n      - "4.0"\n')
        self.checker.workers = 2
        answers = {"ghcr.io/a/b:1.0": "signed", "ghcr.io/a/b@sha256:abc": "queued",
                   "quay.io/c/d:2.0": "not in zot", "quay.io/c/d:3.0": "zot holds x", "quay.io/c/d:4.0": "signed"}
        first = {"ghcr.io/a/b:1.0", "ghcr.io/a/b@sha256:abc", "quay.io/c/d:2.0", "quay.io/c/d:3.0"}
        all_waiting = threading.Barrier(4, timeout=5)  # only passes if two entries of each registry run at the same time
        lock = threading.Lock()
        active, most = {}, {}

        def handle(ref):
            name = ref.split("/")[0]
            with lock:
                active[name] = active.get(name, 0) + 1
                most[name] = max(most.get(name, 0), active[name])
            try:
                if ref in first:
                    all_waiting.wait()
                time.sleep(0.01)
                return answers[ref]
            finally:
                with lock:
                    active[name] -= 1

        with mock.patch.object(self.checker, "handle", side_effect=handle):
            counts = self.checker.cycle()
        self.assertEqual(counts, {"signed": 2, "queued": 1, "not in zot": 1, "refused": 1})
        self.assertEqual(most, {"ghcr.io": 2, "quay.io": 2})

    def test_a_raising_entry_is_refused_and_the_cycle_goes_on(self):
        with mock.patch.object(self.checker, "handle", side_effect=[RuntimeError("boom"), "signed"]):
            counts = self.checker.cycle()
        self.assertEqual(counts, {"refused": 1, "signed": 1})

    def test_every_entry_updates_the_health_file(self):
        self.checker.health = self.lists / "health"
        with mock.patch.object(self.checker, "handle", return_value="signed"):
            self.checker.cycle_entries(["ghcr.io/a/b:1.0"])
        self.assertTrue(self.checker.health.read_text().isdigit())

    def test_progress_is_logged_per_registry(self):
        refs = [f"ghcr.io/a/b:{n}" for n in range(checker.PROGRESS_EVERY + 1)]
        with mock.patch.object(self.checker, "handle", return_value="signed"), self.assertLogs("checker", "INFO") as logs:
            self.checker.cycle_entries(refs)
        self.assertEqual(len(logs.output), 2)
        self.assertIn(f"ghcr.io: {checker.PROGRESS_EVERY} of {len(refs)} entries done", logs.output[0])
        self.assertIn(f"ghcr.io: {len(refs)} of {len(refs)} entries done", logs.output[1])


if __name__ == "__main__":
    unittest.main()
