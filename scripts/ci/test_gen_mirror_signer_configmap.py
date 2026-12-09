import hashlib
import importlib.util
import json
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("gen-mirror-signer-configmap.py")
spec = importlib.util.spec_from_file_location("gen_configmap", SCRIPT)
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)

ENV = {"GITHUB_SHA": "a" * 40, "GITHUB_REPOSITORY": "casperthygesen/talos-gitops", "GITHUB_REF": "refs/heads/main",
       "GITHUB_SERVER_URL": "https://github.com", "GITHUB_RUN_ID": "42"}
LISTS_HASH = "f" * 64


class SourceTests(unittest.TestCase):
    def test_fields_come_from_the_environment(self):
        self.assertEqual(json.loads(gen.source(ENV, LISTS_HASH)), {
            "commit": "a" * 40, "repository": "casperthygesen/talos-gitops", "ref": "refs/heads/main",
            "run": "https://github.com/casperthygesen/talos-gitops/actions/runs/42",
            "lists-sha256": LISTS_HASH})

    def test_each_missing_variable_fails_and_is_named(self):
        for name in gen.SOURCE_ENV:
            env = {k: v for k, v in ENV.items() if k != name}
            with self.assertRaises(SystemExit) as caught:
                gen.source(env, LISTS_HASH)
            self.assertIn(name, str(caught.exception))

    def test_empty_variable_fails(self):
        with self.assertRaises(SystemExit):
            gen.source({**ENV, "GITHUB_SHA": ""}, LISTS_HASH)

    def test_survives_a_block_scalar(self):
        lines = gen.configmap("mirror-source", {"source.json": gen.source(ENV, LISTS_HASH)})
        self.assertIn("  source.json: |", lines)
        self.assertIn("kind: ConfigMap", lines)

    def test_is_not_a_list_file(self):
        self.assertNotIn("source.json", gen.LISTS)


class ListsHashTests(unittest.TestCase):
    FILES = {name: f"{name}: 1\n" for name in gen.LISTS}

    def test_is_the_hash_of_the_mounted_files_in_signer_order(self):
        mounted = b"".join(f"{name}: 1\n".encode() for name in gen.HASHED)
        self.assertEqual(gen.lists_sha256(self.FILES), hashlib.sha256(mounted).hexdigest())

    def test_normalises_the_trailing_newlines_a_block_scalar_drops(self):
        loose = {name: text + "\n\n" for name, text in self.FILES.items()}
        self.assertEqual(gen.lists_sha256(loose), gen.lists_sha256(self.FILES))

    def test_changes_with_a_list_file(self):
        changed = {**self.FILES, "mirrored-helmcharts.yaml": "other\n"}
        self.assertNotEqual(gen.lists_sha256(changed), gen.lists_sha256(self.FILES))

    def test_matches_the_signer_file_list(self):
        spec = importlib.util.spec_from_file_location("s", Path(__file__).resolve().parents[2] / "k8s/infra/registry-system/mirror-signer/signer.py")
        text = spec.loader.get_data(spec.origin).decode()
        for name in gen.HASHED:
            self.assertIn(f'"{name}"', text.split("HASHED_FILES = ")[1].splitlines()[0])


if __name__ == "__main__":
    unittest.main()
