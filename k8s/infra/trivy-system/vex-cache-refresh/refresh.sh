#!/usr/bin/env bash
# Deletes VulnerabilityReports (the operator rescans) when the vex-cache artifact is newer than the last one handled.
# Only a VEX change deletes just the reports of images with VEX statements; a changed ignore file or policy deletes all.
set -euo pipefail
art=/vex-cache
ns=trivy-system

# a run started by hand (Run jobs page, Job named <cronjob>-manual-<time>) always rescans; the stored timestamp stays as it is
if [[ "${JOB_NAME:-}" == *-manual-* ]]; then
  echo "manual run: deleting all VulnerabilityReports"
  kubectl delete vulnerabilityreports.aquasecurity.github.io --all-namespaces --all --wait=false
  exit 0
fi

built=$(cat "${art}/homelab-built-at")
[[ "${built}" =~ ^[0-9]+$ ]] || { echo "bad timestamp in the artifact: ${built}"; exit 1; }
art_ignore=$(cat "${art}/trivyignore.sha256")
art_policy=$(cat "${art}/ignore-policy.sha256")
# older artifacts have no vex-docs.sha256; an empty one means the last document was removed
has_docs=false; art_docs=
if [[ -f "${art}/vex-docs.sha256" ]]; then has_docs=true; art_docs=$(cat "${art}/vex-docs.sha256"); fi
state() { kubectl -n "${ns}" get configmap vex-cache-state -o "jsonpath={.data.$1}"; }
last=$(state built-at)

# one patch, so the hashes never describe another build than built-at; a null drops the stored document hashes
record() {
  kubectl -n "${ns}" patch configmap vex-cache-state --type merge -p "$(jq -n \
    --arg b "${built}" --arg i "${art_ignore}" --arg p "${art_policy}" --arg d "${art_docs}" --argjson h "${has_docs}" \
    '{data: {"built-at": $b, "ignore-sha256": $i, "policy-sha256": $p, "docs-sha256": (if $h then $d else null end)}}')"
}

if [[ -z "${last}" ]]; then echo "first run, recording ${built}"; record; exit 0; fi
if (( built <= last )); then echo "artifact ${built} is not newer than ${last}"; exit 0; fi

# the operator must already mount this build: scan jobs it starts before Reloader restarts it would report with the
# previous VEX data, and the recorded timestamp would keep those reports until they expire
ref=$(kubectl -n "${ns}" get pod "${POD_NAME}" -o jsonpath='{.spec.volumes[?(@.name=="vex-cache")].image.reference}')
if [[ -z "${ref}" ]] || ! kubectl -n "${ns}" get configmap trivy-operator -o jsonpath='{.data.scanJob\.customVolumes}' | grep -qF "\"${ref}\""; then
  echo "the operator config does not mount ${ref} yet, retrying next run"
  exit 0
fi
applied=$(kubectl -n "${ns}" get configmap trivy-operator -o json --show-managed-fields | jq -r '[.metadata.managedFields[]?.time] | max // ""')
oldest=$(kubectl -n "${ns}" get pods -l app.kubernetes.io/name=trivy-operator -o json | jq -r '[.items[].status.startTime // ""] | min // ""')
if [[ -z "${applied}" || -z "${oldest}" || "${oldest}" < "${applied}" ]]; then
  echo "an operator pod started before its config changed (${applied}), retrying next run"
  exit 0
fi

# a missing stored hash (state from before this check) counts as changed
if [[ "$(state ignore-sha256)" != "${art_ignore}" || "$(state policy-sha256)" != "${art_policy}" ]]; then
  # Flux may not have applied the ignore files of this build yet: wait for the next run
  live_ignore=$(kubectl -n "${ns}" get configmap trivy-ignorefile -o jsonpath='{.data.\.trivyignore\.yaml}' | sha256sum | cut -d' ' -f1)
  live_policy=$(kubectl -n "${ns}" get configmap trivy-ignorepolicy -o jsonpath='{.data.ignorePolicy}' | sha256sum | cut -d' ' -f1)
  if [[ "${live_ignore}" != "${art_ignore}" || "${live_policy}" != "${art_policy}" ]]; then
    echo "the live ignore files differ from the artifact, retrying next run"
    exit 0
  fi
  echo "artifact ${built} is newer than ${last} and the ignore file or policy changed: deleting all VulnerabilityReports"
  kubectl delete vulnerabilityreports.aquasecurity.github.io --all-namespaces --all --wait=false
  record
  exit 0
fi

# only VEX changed: select the reports whose image (<registry>/<repository>) has a statement in a document that is new,
# changed or removed since the last handled build; without stored document hashes every image with a statement counts
old_docs=$(state docs-sha256)
have_old=$(kubectl -n "${ns}" get configmap vex-cache-state -o json | jq '.data | has("docs-sha256")')
changed='[]'
if [[ "${have_old}" == true && "${has_docs}" == true ]]; then
  # "<sha256>  <path>" lines of one side that the other lacks; a removed document is listed as well
  changed=$({ comm -13 <(grep . <<< "${old_docs}" | sort) <(grep . <<< "${art_docs}" | sort); comm -23 <(grep . <<< "${old_docs}" | sort) <(grep . <<< "${art_docs}" | sort); } |
    sed 's/^[0-9a-f]*  //' | sort -u | jq -R . | jq -s .)
fi
echo "artifact ${built} is newer than ${last}, only VEX changed: deleting the VulnerabilityReports of images in ${changed}"
kubectl get vulnerabilityreports.aquasecurity.github.io --all-namespaces -o json |
  jq -r --slurpfile idx "${art}/repositories/homelab-vexhub/0.1/index.json" --argjson changed "${changed}" --argjson all "$([[ "${have_old}" == true && "${has_docs}" == true ]] && echo false || echo true)" '
    def repo: capture("repository_url=(?<r>[^&]*)").r | gsub("%2F"; "/"; "i");
    ($idx[0].packages | map(select($all or (.location | IN($changed[]))) | .id | repo)) as $indexed
    # a removed document is gone from the index, so its image comes from the path pkg/oci/<registry>/<repository>/<file>
    | ($changed | map(select(startswith("pkg/oci/")) | sub("^pkg/oci/"; "") | sub("/[^/]*$"; ""))) as $paths
    | ($indexed + $paths) as $repos
    | .items[]
    | select((.report.registry.server + "/" + .report.artifact.repository) as $img | $repos | index($img) != null)
    | "\(.metadata.namespace) \(.metadata.name)"' |
  while read -r n r; do
    kubectl -n "${n}" delete vulnerabilityreports.aquasecurity.github.io "${r}" --wait=false
  done
record
