# Releasing

The images `github-actions-runner`, `github-actions-runner-light`, `github-actions-runner-bootc`, `github-actions-runner-docker`, `mirror-signer`, `claude-runner`, `tools`, `fileserver`, `mosquitto-exporter`, `elevate-granter` and `vm-restart` in `images/` are built, signed and released
automatically. There is no draft to publish and no repo-wide version.

## Write Conventional Commit PR titles

`type(scope)!: summary`, enforced by `.github/workflows/pr-title.yaml`. Squash merge, so the title is the commit subject,
and the release notes list those subjects.

## How an image is released

Each image has a small workflow that calls `.github/workflows/build-release-image.yaml`:

| Image                   | Workflow                           | Runs on                                              |
| ----------------------- | ---------------------------------- | ---------------------------------------------------- |
| `github-actions-runner` | `build-github-actions-runner.yaml` | change to `images/github-actions-runner/**` or `mise.toml`, weekly, manual |
| `github-actions-runner-light` | `build-github-actions-runner-light.yaml` | as `github-actions-runner` (target `light` of the same Dockerfile) |
| `github-actions-runner-bootc` | `build-github-actions-runner-bootc.yaml` | as `github-actions-runner` (target `bootc`) |
| `github-actions-runner-docker` | `build-github-actions-runner-docker.yaml` | as `github-actions-runner` (target `docker`: `ci` plus the Docker daemon) |
| `mirror-signer`         | `build-mirror-signer.yaml`         | change to `images/mirror-signer/**` or `signer.py`, weekly, manual |
| `claude-runner`         | `build-claude-runner.yaml`         | change to `images/claude-runner/**`, weekly, manual  |
| `tools`                 | `build-tools.yaml`                 | change to `images/tools/**`, weekly, manual          |
| `fileserver`            | `build-fileserver.yaml`            | change to `images/fileserver/**`, manual             |
| `mosquitto-exporter`    | `build-mosquitto-exporter.yaml`    | change to `images/mosquitto-exporter/**`, manual     |
| `elevate-granter`       | `build-elevate-granter.yaml`       | change to `images/elevate-granter/**`, manual        |
| `vm-restart`            | `build-vm-restart.yaml`            | change to `images/vm-restart/**`, manual             |

A build of `main` pushes `ghcr.io/casperthygesen/talos-gitops/<image>:<tag>` and `latest` and creates a release. It carries no
signature: the image is in the mirror lists, and the mirror-signer signs its zot copy. A pull request, or a manual run on another branch, builds the image to check it, pushes only its `pr-<n>` tag (same-repository PRs) and comments a Trivy scan against `latest`.
An image whose Dockerfile has a stage `smoke` (`smoke-<target>` when the caller sets `target`) is tested before it is pushed: the workflow builds that stage first, and a failing
check stops the job (`images/github-actions-runner/smoke-test.sh <variant>` runs every tool of a runner variant, `images/mirror-signer/smoke_test.py` the signer's). Each image has its own Trivy scan and pull request comment.
The inputs of an image are pinned (base digests, tool versions), except OS packages:

- A push to `main` releases when the image's files changed since its last release (its newest `<tag-prefix>-*` tag). A
  change to the build workflow alone releases nothing; run the workflow by hand to republish.
- A pull request builds and scans when the image's files or its build workflow changed.
- The weekly run scans the released image and rebuilds without cache only when it has a fixable HIGH or CRITICAL finding
  in what is not pinned (OS packages); the run summary lists them.

| Image                   | Tool version                                                        | Image tag                | Release                       |
| ----------------------- | ------------------------------------------------------------------- | ------------------------ | ----------------------------- |
| `github-actions-runner` | actions/runner (`ARG RUNNER_VERSION`)                               | `2.338.2-20261114.58`    | `runner-2.338.2-20261114.58`  |
| `github-actions-runner-light` | actions/runner (`ARG RUNNER_VERSION`)                         | `2.338.2-20261114.58`    | `light-runner-2.338.2-20261114.58` |
| `github-actions-runner-bootc` | actions/runner (`ARG RUNNER_VERSION`)                         | `2.338.2-20261114.58`    | `bootc-runner-2.338.2-20261114.58` |
| `github-actions-runner-docker` | actions/runner (`ARG RUNNER_VERSION`)                        | `2.338.2-20261114.58`    | `docker-runner-2.338.2-20261114.58` |
| `mirror-signer`         | cosign (`ARG COSIGN_VERSION`)                                       | `3.1.6-20261114.58`      | `signer-3.1.6-20261114.58`    |
| `claude-runner`         | Claude Code (`ARG CLAUDE_CODE_VERSION`)                             | `2.1.311-20261114.58`    | `claude-2.1.311-20261114.58`  |
| `tools`                 | our own version (`ARG TOOLS_VERSION`, bumped by hand)               | `2.0.0-20261201.80`      | `tools-2.0.0-20261201.80`     |
| `fileserver`            | our own version, derived from the commits (see below)               | `0.1.0-20261114.58`      | `fileserver-0.1.0-20261114.58` |

An image of our own (`fileserver`, `mosquitto-exporter`, `elevate-granter`, `vm-restart`) wraps no tool, so its version is the version of its last
release, bumped by the Conventional Commits that touched its files since: `type!:` or a `BREAKING CHANGE:` footer is a major bump,
`feat` a minor one, anything else a patch. A rebuild with no such commit (manual, weekly) keeps the version. The first release after
the `0.0.0` tags comes from the commits since the last `0.0.0` release.

The image tag is valid [semver](https://semver.org): the tool's version, then the build date and run number as the
prerelease, which compare numerically, so newer builds and newer tool versions sort higher. Renovate bumps the two tool
versions, so a bump produces a new tagged image and release on merge. The release name has a prefix. The notes list the
commits that touched the image since the previous release of the same image, and a release is never marked as the
repository's latest one. Deployments pin the tag plus digest, never `latest`.

`.github/workflows/cleanup-images.yaml` deletes old versions of these packages weekly: it keeps the 5 newest tagged images and
`latest`.
`.github/workflows/cleanup-pr-images.yaml` deletes the `pr-<n>` image of a pull request when it closes.

## Patched third-party images

`images/patched/copa.yaml` lists upstream images that [Copacetic](https://project-copacetic.github.io/copacetic/) patches
(OS packages, comprehensive update, `linux/amd64`). `.github/workflows/build-patched-images.yaml` runs on a change to that
directory, weekly and by hand, and pushes `ghcr.io/casperthygesen/talos-gitops/patched/<name>:<tag>-patched`. The summary shows the fixable
HIGH/CRITICAL findings before and after. A pull request from this repository pushes `<tag>-patched-pr<number>` (unsigned,
so it cannot run in the cluster) and scans it; delete the test tags in GHCR when done. Manifests pin the digest of the
patched image, and Renovate bumps it. See `images/patched/README.md`.
