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
        """(status, fields, the commands that ran) of one entry."""
        calls = []
        with mock.patch.object(registry, "run", fakes.fake_run(calls, answers)):
            status, fields = self.checker.handle(ref)
        return status, fields, calls

    def queued(self):
        return [json.loads(path.read_text()) for path in tasks.pending(self.queue)]

    def test_entries(self):
        self.assertEqual(registry.entries(self.lists), ["ghcr.io/a/b:1.0", "ghcr.io/a/b@sha256:abc"])

    def test_not_in_zot(self):
        self.assertEqual(self.handle({})[0], "not_in_zot")

    def test_digest_mismatch_is_refused(self):
        status, fields, _ = self.handle({"skopeo inspect --raw docker://zot:5000/": (0, ZOT_MANIFEST), "skopeo inspect --raw docker://ghcr.io/": (0, UP_MANIFEST)})
        self.assertEqual((status, fields["upstream_digest"]), ("refused", digest(UP_MANIFEST)))
        self.assertEqual(self.queued(), [])

    def test_already_signed_is_not_queued(self):
        status, _, _ = self.handle({"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")})
        self.assertEqual(status, "signed")
        self.assertEqual(self.queued(), [])

    def test_a_missing_signature_is_queued_for_the_signer(self):
        with mock.patch.object(checker, "upstream_verified", return_value=(True, "no-rule")):
            status, fields, _ = self.handle({"skopeo": (0, ZOT_MANIFEST), "cosign verify-attestation": (0, b"")})
        self.assertEqual((status, fields["missing"]), ("queued", "signature"))
        self.assertEqual(self.queued(), [{"ref": "ghcr.io/a/b:1.0", "digest": digest(ZOT_MANIFEST), "upstream_status": "no-rule",
                                          "missing_signature": True, "missing_provenance": False}])

    def test_a_task_that_is_already_waiting_is_not_written_again(self):
        answers = {"skopeo": (0, ZOT_MANIFEST)}
        with mock.patch.object(checker, "upstream_verified", return_value=(True, "no-rule")):
            self.handle(answers)
            status, _, _ = self.handle(answers)
        self.assertEqual(status, "waiting")
        self.assertEqual(len(self.queued()), 1)

    def test_failed_upstream_check_is_not_queued(self):
        with mock.patch.object(checker, "upstream_verified", return_value=(False, "failed")):
            status, fields, _ = self.handle({"skopeo": (0, ZOT_MANIFEST)})
        self.assertEqual((status, fields["reason"]), ("refused", "upstream signature check failed"))
        self.assertEqual(self.queued(), [])

    def test_dry_run_queues_nothing(self):
        self.checker.dry = True
        with mock.patch.object(checker, "upstream_verified", return_value=(True, "no-rule")):
            status, _, _ = self.handle({"skopeo": (0, ZOT_MANIFEST)})
        self.assertEqual(status, "would_sign")
        self.assertEqual(self.queued(), [])

    def test_verified_digest_is_not_checked_again(self):
        answers = {"skopeo": (0, ZOT_MANIFEST), "cosign verify": (0, b"")}
        self.handle(answers)
        status, _, calls = self.handle(answers)
        self.assertEqual(status, "signed")
        self.assertEqual([c[0] for c in calls], ["skopeo"])

    def test_digest_entry_skips_the_upstream_lookup(self):
        status, fields, calls = self.handle({"skopeo": (0, ZOT_MANIFEST)}, "ghcr.io/a/b@sha256:abc")
        self.assertEqual((status, fields["upstream_digest"]), ("refused", "sha256:abc"))  # the pinned digest is compared with zot's
        self.assertEqual([c[0] for c in calls], ["skopeo"])

    def test_cycle_overlaps_registries_and_limits_each_one_to_the_workers(self):
        (self.lists / "mirrored-images.yaml").write_text(IMAGES + 'quay.io:\n  images:\n    c/d:\n      - "2.0"\n      - "3.0"\n      - "4.0"\n')
        self.checker.workers = 2
        answers = {"ghcr.io/a/b:1.0": "signed", "ghcr.io/a/b@sha256:abc": "queued",
                   "quay.io/c/d:2.0": "not_in_zot", "quay.io/c/d:3.0": "refused", "quay.io/c/d:4.0": "signed"}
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
                return answers[ref], {}
            finally:
                with lock:
                    active[name] -= 1

        with mock.patch.object(self.checker, "handle", side_effect=handle):
            counts = self.checker.cycle()
        self.assertEqual(counts, {"signed": 2, "queued": 1, "not_in_zot": 1, "refused": 1})
        self.assertEqual(most, {"ghcr.io": 2, "quay.io": 2})

    def test_a_raising_entry_is_refused_and_the_cycle_goes_on(self):
        with mock.patch.object(self.checker, "handle", side_effect=[RuntimeError("boom"), ("signed", {})]):
            counts = self.checker.cycle()
        self.assertEqual(counts, {"error": 1, "signed": 1})

    def test_every_entry_updates_the_health_file(self):
        self.checker.health = self.lists / "health"
        with mock.patch.object(self.checker, "handle", return_value=("signed", {})):
            self.checker.cycle_entries(["ghcr.io/a/b:1.0"])
        self.assertTrue(self.checker.health.read_text().isdigit())

    def test_one_line_per_image_and_one_per_registry(self):
        refs = ["ghcr.io/a/b:1.0", "ghcr.io/a/c:2.0"]
        with mock.patch.object(self.checker, "handle", return_value=("signed", {"digest": "sha256:x"})), self.assertLogs("checker", "DEBUG") as logs:
            self.checker.cycle_entries(refs)
        lines = [record.getMessage() for record in logs.records]
        self.assertEqual(sorted(line.rsplit(" secs=", 1)[0] for line in lines[:2]),
                         [f"event=image reg=ghcr.io image={image} status=signed digest=sha256:x" for image in ("a/b:1.0", "a/c:2.0")])
        self.assertRegex(lines[2], r"^event=registry reg=ghcr.io entries=2 secs=\d+ signed=2$")

    def test_levels_say_what_needs_attention(self):
        results = iter([("signed", {}), ("queued", {}), ("not_in_zot", {}), ("refused", {})])
        refs = [f"ghcr.io/a/b:{n}" for n in range(4)]
        with mock.patch.object(self.checker, "workers", 1), mock.patch.object(self.checker, "handle", side_effect=lambda ref: next(results)), \
                self.assertLogs("checker", "DEBUG") as logs:
            self.checker.cycle_entries(refs)
        self.assertEqual([(r.levelname, r.getMessage().split(" status=")[1].split()[0]) for r in logs.records[:4]],
                         [("DEBUG", "signed"), ("INFO", "queued"), ("WARNING", "not_in_zot"), ("WARNING", "refused")])

    def test_a_value_with_spaces_or_newlines_stays_in_its_field(self):
        self.assertEqual(registry.logfmt(a="x", b="two words", c="line\nforged=1", d=""), 'a=x b="two words" c="line\\nforged=1" d=""')

if __name__ == "__main__":
    unittest.main()
