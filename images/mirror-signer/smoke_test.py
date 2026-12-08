"""Smoke tests of the mirror-signer image: run in exec form during the build (stage smoke), the image has no shell."""
import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile

failed = False


def check(what, ok, detail=""):
    global failed
    print(("ok:   " if ok else "FAIL: ") + what + ("" if ok else f": {detail[:600]}"))
    failed = failed or not ok


def run(*cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True)
    except OSError as exc:
        return False, repr(exc)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


for tool, args in (("cosign", ["version"]), ("skopeo", ["--version"])):
    ok, out = run(f"/usr/local/bin/{tool}", *args)
    check(f"{tool} {' '.join(args)}", ok, out)

try:
    import yaml  # noqa: E402

    check("PyYAML loads", yaml.safe_load("a: [1, 2]") == {"a": [1, 2]})
    import ssl, urllib.request  # noqa: E401,F401,E402

    check("Python ssl and urllib import", True)
except Exception as exc:  # noqa: BLE001
    check("Python imports", False, repr(exc))

try:
    compile(pathlib.Path("/tmp/signer.py").read_text(), "signer.py", "exec")
    check("signer.py compiles with this Python", True)
except SyntaxError as exc:
    check("signer.py compiles with this Python", False, repr(exc))

check("a CA bundle for TLS", pathlib.Path("/etc/ssl/certs/ca-certificates.crt").is_file())
check("skopeo policy", pathlib.Path("/etc/containers/policy.json").is_file())

# skopeo copies an OCI index with an artifactType, digests preserved (the apt skopeo 1.13.3 cannot): the mirror relies on it
with tempfile.TemporaryDirectory() as tmp:
    root = pathlib.Path(tmp)
    src = root / "src"
    blobs = src / "blobs" / "sha256"
    blobs.mkdir(parents=True)

    def put(data: bytes) -> tuple[str, int]:
        digest = hashlib.sha256(data).hexdigest()
        (blobs / digest).write_bytes(data)
        return digest, len(data)

    empty, empty_size = put(b"{}")
    layer, layer_size = put(b"layer")
    artifact = "application/vnd.example.sbom"
    manifest = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "artifactType": artifact,
        "config": {"mediaType": "application/vnd.oci.empty.v1+json", "digest": f"sha256:{empty}", "size": empty_size},
        "layers": [{"mediaType": "application/vnd.example.layer", "digest": f"sha256:{layer}", "size": layer_size}],
    }
    mdigest, msize = put(json.dumps(manifest).encode())
    index = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.index.v1+json",
        "manifests": [{
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "artifactType": artifact,
            "digest": f"sha256:{mdigest}",
            "size": msize,
            "platform": {"architecture": "amd64", "os": "linux"},
        }],
    }
    idigest, isize = put(json.dumps(index).encode())
    (src / "index.json").write_text(json.dumps({
        "schemaVersion": 2,
        "manifests": [{
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "digest": f"sha256:{idigest}",
            "size": isize,
            "annotations": {"org.opencontainers.image.ref.name": "t"},
        }],
    }))
    (src / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')
    ok, out = run("/usr/local/bin/skopeo", "copy", "--all", "--preserve-digests", f"oci:{src}:t", f"oci:{root / 'dst'}:t")
    same = ok and json.loads((root / "dst" / "index.json").read_text())["manifests"][0]["digest"] == f"sha256:{idigest}"
    check("skopeo copies an OCI index with an artifactType, digests preserved", same, out)

sys.exit(1 if failed else 0)
