# mirror-signer

Signs and attests the mirror copies in zot that the lists of `.github/mirror/` name, with the images key (`cosign/images.pub`). Nodes
pull only from zot and Talos accepts only copies with this signature (`patches/shared/image-verification.yaml`), so this Job is
what makes a mirrored image usable. The mirror workflows copy; they hold no signing key.

## How a run works

```mermaid
flowchart TD
    lists[(mirror lists<br/>ConfigMap mirror-lists)] --> triage
    subgraph run["signer.py, one pass"]
        triage["Triage (zot only)<br/>list tags, read manifest and referrers"]
        triage -->|no signature or provenance| first[Unsigned first]
        triage -->|both present| rest[Then the rest]
        first --> check
        rest --> check
        check{"cosign verify +<br/>verify-attestation<br/>images key, offline"}
        check -->|both verify| signed([signed])
        check -->|missing| upstream["Resolve upstream digest<br/>(skopeo inspect)"]
        upstream -->|differs from zot| refused([refused])
        upstream -->|same| verify["upstream_verify.py<br/>mirror-verify.yaml rules"]
        verify -->|no rule, or an enforced rule fails| refused
        verify -->|ok| write["cosign sign / attest<br/>images key, offline"]
        write --> wrote([wrote])
    end
    zot[(zot<br/>192.168.1.240:5000)] -.mTLS.- triage
    zot -.mTLS.- check
    write -.mTLS, identity signer.-> zot
    upstream -.internet.- reg[(upstream registries)]
    verify -.internet.- sig[(Sigstore: Rekor, Fulcio, TUF)]
```

Every copy also gets a legacy signature, the `sha256-<hex>.sig` tag (`cosign sign --new-bundle-format=false`, same images key, no Sigstore services), next to the bundle. Talos and zot read the bundle; the legacy one is for hosts that verify with podman, whose
`containers/image` reads only that format (`sigstoreSigned` in a `policy.json`, with `use-sigstore-attachments: true` for zot in `registries.d`). A copy that already has the bundle and the provenance gets only the legacy signature, without a check of upstream (the bundle vouches
for the digest); the log line shows `missing=legacy`.

Entries go in two groups: those whose zot copy lacks a signature or a provenance go first, as OCI referrers (cosign 3 Sigstore bundles,
told apart by `dev.sigstore.bundle.predicateType`) or as `sha256-<hex>.sig` / `.att` tags (older cosign). A new copy then gets signed
in seconds instead of waiting for the checks of all the others. The triage only sets the order: every entry is still verified with
cosign. Within a group there is one worker per registry, each going through its entries in order.

A copy is signed only when zot holds the digest upstream serves and the upstream check allows it: every repository needs a rule in
`mirror-verify.yaml` (a signature check, a provenance check, or `unsigned: true`), and one without a rule is refused. The signature carries the
annotations `source`, `source-digest` and `upstream-verified` (`verified:<identity>`, `unsigned`, or `failed` for a rule with `enforce: false` whose check failed). The provenance is a SLSA v1 attestation naming the source image, the
hash of the lists, and the publish run the lists came from: `internalParameters` carries `source-commit`, `source-repository` and
`source-ref`, and `runDetails.metadata.invocationId` is the URL of the run. The commit is the one `publish-manifests.yaml` ran on,
read from `source.json`. The signer copies the lists once at start and uses that copy for the whole run (entries, upstream rules and the
hash), so a publish during the Job changes nothing. `source.json` carries `lists-sha256`, the hash of the list files and of `mirror-verify.yaml` published with it;
if it differs from the hash of the copy, the two ConfigMaps hold different revisions. Without a readable `source.json`, or with that
mismatch, the signer logs `source_missing` and refuses to sign: every copy that lacks a signature or provenance counts as `error`
(whatever else is wrong with it) and the Job fails; copies that are already signed are unaffected.

## What needs the internet

| Step | Talks to | Internet |
|---|---|---|
| Triage, own-key verify | zot | no |
| Sign, attest | zot | no |
| Upstream digest | upstream registries | yes, only for entries about to be signed |
| Upstream signature and provenance check | upstream registries, Sigstore | yes, same entries (the provenance attestation is read from the same registry and checked against the same Sigstore services) |

Signing and checking with the images key need no Sigstore service: verify runs with `--insecure-ignore-tlog`, and sign and attest
use a signing config that names no service, so there is no TUF refresh per call and no Rekor entry. Talos checks a `publicKey` rule
the same way, with the key alone, and so does zot's `trust` extension behind `ZotUntrustedImages`. Check our signatures by hand with `cosign verify --key cosign/images.pub --insecure-ignore-tlog`; without the flag cosign asks for a Rekor entry they do not have. The egress policy is `mirror-signer` in `../networkpolicy.yaml`.

## Files

| File | What |
|---|---|
| `signer.py` | The signer. Its ConfigMap `mirror-signer-code` is generated at publish by `scripts/ci/gen-mirror-signer-configmap.py`, together with `scripts/ci/upstream_verify.py`, which the mirror workflows share. |
| `cronjob.yaml` | Runs `signer.py` in the `mirror-signer` image (chiselled Python with cosign, skopeo and PyYAML; no shell). |
| `secret.enc.yaml` | `mirror-signer-key`: `cosign.key`, `cosign.password` (SOPS). |
| `cosign.pub` | Public half of `cosign.key`, ConfigMap `mirror-signer-pub`. |
| `zot-ca.crt` | CA of zot's certificate. The client certificate is `zot-client-signer` (`../../post/mirror-signer-system/`), which zot maps to the identity allowed to write signatures. |

The lists are the ConfigMap `mirror-lists` (`../mirror-lists`, its own Flux Kustomization), also generated at publish. The same
directory holds `mirror-source` (`source.json`: commit, repository, ref, run URL and list hash of the publish run, mounted at `/source`).
It changes with every published commit, so the CronJob lists it in `configmaps.exclude.reloader.stakater.com/reload`: a new commit
alone starts no Job, and the next run reads the current file.

## Running it

- Daily at 02:17 UTC, and whenever the lists, the code or the key change (not `mirror-source`) (Reloader creates a Job from the CronJob).
- By hand: the Run jobs page, or `kubectl create job --from=cronjob/mirror-signer <name>`.
- `DRY_RUN=1` logs `would_sign` instead of signing.
- A failed run is not retried; the next schedule or change runs it again. The Job fails when a command failed; refusals and
  missing copies are warnings.

## Logs

One line per event: `<UTC timestamp> [<LEVEL>] [signer] event=... key=value ...`.

| Level | Status |
|---|---|
| `DEBUG` | `signed`: already signed |
| `INFO` | `wrote`, `would_sign`, and `start`, `run_start`, `run_done` |
| `WARN` | `not_in_zot`, `refused` (digests differ, upstream not verified, or no rule) |
| `ERROR` | `error`: a command failed |

`run_start` reports `unsigned_first` (entries in the first group), `untriaged` and `triage_secs`; on a quiet day `unsigned_first` is 0 or close. The triage stops after 60 s (30 s per command), and an entry it did not finish goes first, so a slow zot delays signing by a minute at most.

## The signer's own image

The Job runs on a mirror copy, and nodes pull only signed copies, so a new signer image must be signed by the old one. Renovate bumps
the image in a pull request of its own (`.github/renovate.json5`). The list bump of the same image starts a Job on the old image, which
signs the new digest, and `.github/workflows/mirror-signer-image.yaml` fails the image bump until that signature is in zot: re-run it
once the list bump is in.

## Online zone design

The main cluster is meant to run without the internet. Everything above that needs it, the upstream digest and the upstream
signature check, is the part that moves out:

- The signer runs in an online zone that reaches the upstream registries and Sigstore, and zot over mTLS with the `signer` client
  certificate. The signing key lives there only.
- The main cluster keeps public keys only: Talos, zot's `trust` extension and the signature alert check copies offline against
  `cosign/images.pub`. No in-cluster check calls Sigstore or an upstream registry.
- Signing already needs no Sigstore service, and the triage and own-key checks read only zot, so they move unchanged. The egress
  policy for upstream registries and `*.sigstore.dev` moves with the signer and leaves the main cluster.
- Outside the Talos nodes, the signer's image no longer needs to be signed by its predecessor, and `mirror-signer-image.yaml` can go.
