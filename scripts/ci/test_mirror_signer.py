import importlib.util
import json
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
        for broken in ({**SOURCE, "commit": " "}, {k: v for k, v in SOURCE.items() if k != "run"}):
            with self.assertRaises(ValueError) as caught:
                signer.load_source(self.write("source.json", json.dumps(broken)))
            self.assertRegex(str(caught.exception), "commit|run")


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
    def make(self, source=True):
        lists = self.dir / "lists"
        lists.mkdir()
        for name in signer.LIST_FILES:
            (lists / name).write_text(name)
        if source:
            self.write("source.json", json.dumps(SOURCE))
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

    def test_source_does_not_change_the_lists_hash(self):
        with_source = self.make().lists_hash()
        (self.dir / "source.json").write_text(json.dumps({**SOURCE, "commit": "d" * 40}))
        self.assertEqual(self.signer.lists_hash(), with_source)

    def test_loads_the_source(self):
        self.assertEqual(self.make().source, SOURCE)
        self.assertEqual(self.signer.source_error, "")

    def test_missing_source_is_recorded(self):
        made = self.make(source=False)
        self.assertIsNone(made.source)
        self.assertIn("source.json", made.source_error)

    def test_missing_source_refuses_to_sign_and_counts_as_error(self):
        made = self.make(source=False)
        calls = []
        original = (signer.digest_of, signer.run, signer.upstream_verified)
        signer.digest_of = lambda ref, timeout=300: "sha256:" + "e" * 64
        signer.run = lambda cmd, env=None, timeout=300: calls.append(cmd) or signer.subprocess.CompletedProcess(cmd, 1, b"", b"no")
        signer.upstream_verified = lambda *args: (True, "verified:x")
        try:
            status, fields = made.check("docker.io/library/a@sha256:" + "e" * 64)
        finally:
            signer.digest_of, signer.run, signer.upstream_verified = original
        self.assertEqual(status, "error")
        self.assertIn("not signing", fields["reason"])
        self.assertFalse([c for c in calls if c[:2] in (["cosign", "sign"], ["cosign", "attest"])])


if __name__ == "__main__":
    unittest.main()
