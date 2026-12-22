
# Define shell
SHELL = /usr/bin/env bash

# Define phony targets to avoid file conflicts
.PHONY: render-manifests-incremental render-manifests update-mirror-talos update-mirror-flux update-isolated-flux update-isolated-scan-targets render-manifests-zot zot-up zot-down schemas kind-up kind-verify kind-down

PROJECT_ROOT := $(shell git rev-parse --show-toplevel)
export CONTEXT=$(BUILD_CONTEXT)

# Directories that contain both helm-release.yaml and helm-repository.yaml
HELM_DIRS := $(shell \
  find ./k8s -type f -name helm-release.yaml -print0 \
  | xargs -0 -n1 dirname \
  | while read d; do \
      [ -f "$$d/helm-repository.yaml" ] && echo "$$d"; \
    done \
  | sort -u \
)


RENDER_STAMPS := $(addsuffix /rendered/.dummy,$(HELM_DIRS))

# render manifest updates .dummy
# if any %/helm-release.yaml %/helm-repository.yaml is NEWER than your local .dummy
# an incremental render will be performed
render-manifests-incremental: $(RENDER_STAMPS)

%/rendered/.dummy: %/helm-release.yaml %/helm-repository.yaml
	@mkdir -p $(@D)
	cd $(@D)/.. && $(PROJECT_ROOT)/scripts/ci/render-manifests.sh
	@touch $@

# Fallback: always rerun renders, regardless of timestamps
# Renders every component by default; override RENDER_DIRS="dir1 dir2" to limit it
ifeq ($(strip $(RENDER_DIRS)),)
override RENDER_DIRS := $(HELM_DIRS)
endif
render-manifests:
	@set -e; \
	for d in $(RENDER_DIRS); do \
	  mkdir -p "$$d/rendered"; \
	  (cd "$$d" && $(PROJECT_ROOT)/scripts/ci/render-manifests.sh); \
	done

# Writes .github/mirror/mirrored-images-talos.yaml for KUBERNETES_VERSION in .github/mirror/talos.env (needs talosctl and PyYAML)
update-mirror-talos:
	python3 scripts/ci/update-mirror-talos.py

# Sets the Flux controller entries in .github/mirror/mirrored-images.yaml to the digests of distribution.version of the FluxInstance (needs flux, flux-operator and PyYAML)
update-mirror-flux:
	python3 scripts/ci/update-mirror-flux.py

# Renders the Flux of the homelab-runners cluster at the same distribution.version, pinned by digest (needs flux, yq and PyYAML)
update-isolated-flux:
	./scripts/ci/update-isolated-flux.sh

# The CronJob that makes trivy-operator scan the images of the homelab-runners cluster (needs PyYAML)
update-isolated-scan-targets:
	python3 scripts/ci/gen-isolated-scan-targets.py

# A local zot with the cluster's pull-through caches (scripts/zot/compose.yaml), to render the way an in-cluster runner does
# (docs/registry-mirrors.md). The first render fills the cache from upstream, later ones read it.
#   make render-manifests-zot [RENDER_DIRS="dir1 dir2"]   starts zot if needed, renders through it, leaves it running
#   make zot-down                                          stops it; the cache volume stays (`down -v` on the compose file empties it)
ZOT_COMPOSE := docker compose -f $(PROJECT_ROOT)/scripts/zot/compose.yaml

zot-up:
	$(ZOT_COMPOSE) up -d
	@for i in $$(seq 1 30); do curl -fs -o /dev/null http://localhost:5000/v2/ && exit 0; sleep 1; done; \
	  echo "zot did not become ready on localhost:5000" >&2; exit 1

zot-down:
	$(ZOT_COMPOSE) down

render-manifests-zot: export ZOT_MIRROR_GHCR := localhost:5000/ghcr.io
render-manifests-zot: export ZOT_MIRROR_QUAY := localhost:5000/quay.io
render-manifests-zot: export ZOT_MIRROR_K8S := localhost:5000/registry.k8s.io
render-manifests-zot: zot-up
	$(MAKE) render-manifests

# The schemas for FLUX_SCHEMA_OFFLINE=1 scripts/validate.sh: the built-in catalog, which the flux-schema image carries (needs the network), and the CRDs of the repository
schemas:
	mkdir -p .cache
	crane export ghcr.io/fluxcd/flux-schema:v$$(flux-schema version) - | tar -x -C .cache catalog/latest
	flux-schema extract crd $$(git grep -l -E '^kind: "?CustomResourceDefinition' -- k8s) --output-dir .cache/catalog/latest
	@# no file of the repository has the CRDs that Cilium creates itself or that the Traefik chart installs: take them from the ecosystem catalog
	for s in cilium.io/ciliumnetworkpolicy_v2 cilium.io/ciliumclusterwidenetworkpolicy_v2 cilium.io/ciliumegressgatewaypolicy_v2 traefik.io/ingressroute_v1alpha1 traefik.io/middleware_v1alpha1; do \
	  mkdir -p .cache/catalog/latest/$${s%/*} && curl -fsSL https://schemas.fluxoperator.dev/catalog/$$s.json -o .cache/catalog/latest/$$s.json; \
	done

# A single-node kind cluster that runs the homelab Flux graph (docs/kind.md). KIND_RUNTIME=docker uses Docker, not rootful podman.
kind-up:
	$(PROJECT_ROOT)/scripts/kind/up.sh

kind-verify:
	$(PROJECT_ROOT)/scripts/kind/verify.sh

kind-down:
	$(PROJECT_ROOT)/scripts/kind/down.sh
