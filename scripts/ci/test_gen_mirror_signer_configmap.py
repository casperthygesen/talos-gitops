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


class SourceTests(unittest.TestCase):
    def test_fields_come_from_the_environment(self):
        self.assertEqual(json.loads(gen.source(ENV)), {
            "commit": "a" * 40, "repository": "casperthygesen/talos-gitops", "ref": "refs/heads/main",
            "run": "https://github.com/casperthygesen/talos-gitops/actions/runs/42"})

    def test_each_missing_variable_fails_and_is_named(self):
        for name in gen.SOURCE_ENV:
            env = {k: v for k, v in ENV.items() if k != name}
            with self.assertRaises(SystemExit) as caught:
                gen.source(env)
            self.assertIn(name, str(caught.exception))

    def test_empty_variable_fails(self):
        with self.assertRaises(SystemExit):
            gen.source({**ENV, "GITHUB_SHA": ""})

    def test_survives_a_block_scalar(self):
        lines = gen.configmap("mirror-source", {"source.json": gen.source(ENV)})
        self.assertIn("  source.json: |", lines)
        self.assertIn("kind: ConfigMap", lines)

    def test_is_not_a_list_file(self):
        self.assertNotIn("source.json", gen.LISTS)


if __name__ == "__main__":
    unittest.main()
