import tempfile
import unittest
from pathlib import Path

import mirror_plan

DIGEST = "sha256:" + "ab" * 32


class MirrorPlanTests(unittest.TestCase):
    def list_file(self, text):
        path = Path(tempfile.mkdtemp()) / "list.yaml"
        path.write_text(text)
        return path

    def test_entries_of_a_list(self):
        path = self.list_file(f'ghcr.io:\n  images:\n    a/b:\n      - "1.0"\n      - "{DIGEST}" # 2.0\n')
        self.assertEqual(
            mirror_plan.wanted([path]),
            [
                {"repo": "ghcr.io/a/b", "tag": "1.0", "stored_tag": "1.0"},
                {"repo": "ghcr.io/a/b", "tag": DIGEST, "stored_tag": "pin-" + "ab" * 8},
            ],
        )

    def test_only_takes_a_tag_or_a_digest_and_refuses_an_unknown_entry(self):
        entries = [mirror_plan.entry("ghcr.io/a/b", "1.0"), mirror_plan.entry("ghcr.io/a/b", DIGEST)]
        self.assertEqual(mirror_plan.only(entries, "ghcr.io/a/b:1.0"), entries[:1])
        self.assertEqual(mirror_plan.only(entries, f"ghcr.io/a/b@{DIGEST}"), entries[1:])
        with self.assertRaises(SystemExit):
            mirror_plan.only(entries, "ghcr.io/a/b:2.0")

    def test_an_empty_mirror_misses_everything(self):
        entries = [mirror_plan.entry("ghcr.io/a/b", "1.0"), mirror_plan.entry("ghcr.io/a/b", DIGEST)]
        self.assertEqual(mirror_plan.missing(entries, ""), entries)

    def test_a_digest_entry_is_mirrored_by_its_pin_tag(self):
        entries = [mirror_plan.entry("ghcr.io/a/b", "1.0"), mirror_plan.entry("ghcr.io/a/b", DIGEST)]
        mirror = "ghcr.io/a/b 1.0\nghcr.io/a/b pin-" + "ab" * 8 + "\n"
        self.assertEqual(mirror_plan.missing(entries, mirror), [])
        self.assertEqual(mirror_plan.missing(entries, "ghcr.io/a/b 1.0\n"), entries[1:])

    def test_a_tag_of_another_repository_does_not_count(self):
        entries = [mirror_plan.entry("ghcr.io/a/b", "1.0")]
        self.assertEqual(mirror_plan.missing(entries, "ghcr.io/a/c 1.0\n"), entries)

    def test_force_copies_everything(self):
        entries = [mirror_plan.entry("ghcr.io/a/b", "1.0")]
        self.assertEqual(mirror_plan.missing(entries, "ghcr.io/a/b 1.0\n", force=True), entries)


if __name__ == "__main__":
    unittest.main()
