import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CI = Path(__file__).parent
ZOT = "192.168.1.240:5000/ghcr.io/a/b"
OLD = "sha256:" + "11" * 32
NEW = "sha256:" + "22" * 32


def conf(tag, digest):
    return f"[Container]\n# a comment\nImage={ZOT}:{tag}@{digest}\nEnvironment=X=1\n"


class RunnerSiteConfTests(unittest.TestCase):
    def test_a_retagged_pin_in_a_conf_file_names_the_image_it_replaces(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "old.conf").write_text(conf("1.0", OLD))
        (tmp / "new.conf").write_text(conf("1.1", NEW))
        tuples = subprocess.run(
            [sys.executable, str(CI / "extract_images.py"), tmp / "old.conf", tmp / "new.conf", "k8s/vm/runner-site.conf"],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(tuples.stderr, "")
        (tmp / "tuples.json").write_text(tuples.stdout)
        out = subprocess.run([sys.executable, str(CI / "old-refs.py"), tmp / "tuples.json"], check=True, capture_output=True, text=True)
        old = f"ghcr.io/a/b@{OLD}"
        # keyed by the pin and by the tag: a mirror list entry is either
        self.assertEqual(json.loads(out.stdout), {f"ghcr.io/a/b@{NEW}": old, "ghcr.io/a/b:1.1": old})


if __name__ == "__main__":
    unittest.main()
