import hashlib
import importlib.util
import json
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path

try:
    import yaml  # noqa: F401
except ImportError:  # entries() is not tested here; the module only needs the name
    sys.modules["yaml"] = types.ModuleType("yaml")

SIGNER = Path(__file__).resolve().parents[2] / "k8s/infra/registry-system/mirror-signer/signer.py"
spec = importlib.util.spec_from_file_location("mirror_signer", SIGNER)
signer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(signer)

SOURCE = {"commit": "a" * 40, "repository": "casperthygesen/talos-gitops", "ref": "refs/heads/main",
          "run": "https://github.com/casperthygesen/talos-gitops/actions/runs/42"}
LISTS_HASH = hashlib.sha256(b"".join(name.encode() for name in signer.HASHED_FILES)).hexdigest()
SOURCE["lists-sha256"] = LISTS_HASH


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name, text):
        (self.dir / name).write_text(text)
        return self.dir / name


class LoadSourceTests(Case):
    def test_reads_the_fields(self):
        path = self.write("source.json", json.dumps(SOURCE))
        self.assertEqual(signer.load_source(path), SOURCE)

    def test_missing_file_raises(self):
        with self.assertRaises(ValueError):
            signer.load_source(self.dir / "absent.json")

    def test_invalid_json_raises(self):
        with self.assertRaises(ValueError):
            signer.load_source(self.write("source.json", "{"))

    def test_not_an_object_raises(self):
        with self.assertRaises(ValueError):
            signer.load_source(self.write("source.json", "[]"))

    def test_empty_or_absent_field_raises_and_names_it(self):
        for broken in ({**SOURCE, "commit": " "}, {k: v for k, v in SOURCE.items() if k != "run"}, {k: v for k, v in SOURCE.items() if k != "lists-sha256"}):
            with self.assertRaises(ValueError) as caught:
                signer.load_source(self.write("source.json", json.dumps(broken)))
            self.assertRegex(str(caught.exception), "commit|run|lists-sha256")


class ProvenanceTests(unittest.TestCase):
    def test_carries_the_source_and_keeps_the_builder(self):
        predicate = signer.provenance("docker.io/library/a:1", "sha256:" + "b" * 64, "mirror-signer", "c" * 64, SOURCE)
        build = predicate["buildDefinition"]
        self.assertEqual(build["buildType"], "https://github.com/casperthygesen/talos-gitops/mirror-signer/v1")
        self.assertEqual(build["internalParameters"], {
            "lists-sha256": "c" * 64, "source-commit": SOURCE["commit"],
            "source-repository": SOURCE["repository"], "source-ref": SOURCE["ref"]})
        self.assertEqual(predicate["runDetails"], {"builder": {"id": "mirror-signer"}, "metadata": {"invocationId": SOURCE["run"]}})
        self.assertEqual(build["resolvedDependencies"][0]["digest"], {"sha256": "b" * 64})


class SignerTests(Case):
    def make(self, source=True, source_data=None):
        lists = self.dir / "lists"
        lists.mkdir()
        for name in signer.HASHED_FILES:
            (lists / name).write_text(name)
        if source:
            self.write("source.json", json.dumps(source_data or SOURCE))
        env = {"ZOT": "zot:5000", "LISTS_DIR": str(lists), "SOURCE_FILE": str(self.dir / "source.json")}
        self.signer = signer.Signer.__new__(signer.Signer)
        # the TLS context needs a real CA; the rest of __init__ is what is under test
        original = signer.ssl.create_default_context
        signer.ssl.create_default_context = lambda **_: None
        try:
            signer.Signer.__init__(self.signer, env)
        finally:
            signer.ssl.create_default_context = original
        return self.signer

    def test_lists_are_snapshotted_once(self):
        made = self.make()
        before = made.lists_sha256
        for name in signer.HASHED_FILES:
            (self.dir / "lists" / name).write_text("published during the run")
        self.assertEqual(before, LISTS_HASH)
        self.assertEqual(made.lists_sha256, before)
        self.assertNotEqual(made.lists, self.dir / "lists")
        self.assertEqual((made.lists / signer.LIST_FILES[0]).read_text(), signer.LIST_FILES[0])

    def test_snapshot_skips_configmap_bookkeeping(self):
        lists = self.dir / "lists"
        lists.mkdir()
        (lists / "..2026_01_01").mkdir()
        (lists / ".hidden").write_text("x")
        (lists / "a.yaml").write_text("a")
        self.assertEqual([p.name for p in signer.snapshot(lists, self.dir / "copy").iterdir()], ["a.yaml"])

    def test_source_does_not_change_the_lists_hash(self):
        with_source = self.make().lists_sha256
        self.assertEqual(self.make_again({**SOURCE, "commit": "d" * 40}).lists_sha256, with_source)
        self.assertEqual(json.loads((self.dir / "source.json").read_text())["commit"], "d" * 40)

    def make_again(self, source_data):
        shutil.rmtree(self.dir / "lists")
        return self.make(source_data=source_data)

    def test_snapshot_reads_one_configmap_generation(self):
        lists = self.dir / "lists"
        generation = lists / "..2026_01_01"
        generation.mkdir(parents=True)
        (generation / "a.yaml").write_text("a")
        (lists / "..data").symlink_to("..2026_01_01")
        (lists / "a.yaml").symlink_to("..data/a.yaml")
        (lists / "stray.yaml").write_text("not in the generation that ..data names")
        copy = signer.snapshot(lists, self.dir / "copy")
        self.assertEqual([p.name for p in copy.iterdir()], ["a.yaml"])

    def test_lists_hash_mismatch_refuses_to_sign(self):
        made = self.make(source_data={**SOURCE, "lists-sha256": "0" * 64})
        self.assertIsNone(made.source)
        self.assertIn("different revisions", made.source_error)
        self.assertEqual(self.run_check(made)[0], "error")

    def test_loads_the_source(self):
        self.assertEqual(self.make().source, SOURCE)
        self.assertEqual(self.signer.source_error, "")

    def test_missing_source_is_recorded(self):
        made = self.make(source=False)
        self.assertIsNone(made.source)
        self.assertIn("source.json", made.source_error)

    def run_check(self, made, mirrored="e" * 64, upstream=None, allowed=True, signed=False):
        calls = []
        original = (signer.digest_of, signer.run, signer.upstream_verified)
        signer.digest_of = lambda ref, timeout=300: "sha256:" + (upstream or mirrored) if "zot" not in ref else "sha256:" + mirrored
        signer.run = lambda cmd, env=None, timeout=300: calls.append(cmd) or signer.subprocess.CompletedProcess(cmd, 0 if signed else 1, b"", b"no")
        signer.upstream_verified = lambda *args: (allowed, "verified:x" if allowed else "failed")
        try:
            status, fields = made.check("docker.io/library/a:1")
        finally:
            signer.digest_of, signer.run, signer.upstream_verified = original
        self.calls = calls
        return status, fields

    def test_missing_source_refuses_to_sign_and_counts_as_error(self):
        status, fields = self.run_check(self.make(source=False))
        self.assertEqual(status, "error")
        self.assertIn("not signing", fields["reason"])
        self.assertFalse([c for c in self.calls if c[:2] in (["cosign", "sign"], ["cosign", "attest"])])

    def test_missing_source_is_an_error_even_when_the_copy_is_refused(self):
        made = self.make(source=False)
        self.assertEqual(self.run_check(made, upstream="f" * 64)[0], "error")  # digests differ
        self.assertEqual(self.run_check(made, allowed=False)[0], "error")  # upstream not verified

    def test_missing_source_leaves_signed_copies_alone(self):
        self.assertEqual(self.run_check(self.make(source=False), signed=True)[0], "signed")

    def test_refusals_stay_refusals_with_a_source(self):
        made = self.make()
        self.assertEqual(self.run_check(made, upstream="f" * 64)[0], "refused")
        self.assertEqual(self.run_check(made, allowed=False)[0], "refused")


if __name__ == "__main__":
    unittest.main()
