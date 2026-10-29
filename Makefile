KC_REPO := .kcmd/knowledge-catalog
OKF_DEMO := $(KC_REPO)/toolbox/mdcode/demo/okf
BUNDLE ?= $(CURDIR)/okf/acme_retail
# kcmd reads project and region from gcloud config; these env vars override it for one run.
GCLOUD_ENV = set -a && . ./.env && set +a && export CLOUDSDK_CORE_PROJECT="$$GOOGLE_CLOUD_PROJECT" CLOUDSDK_COMPUTE_REGION="$$KC_LOCATION"

install:
	uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt

playground:
	.venv/bin/adk web . --port 8501 --reload_agents

# Build kcmd (Knowledge Catalog Metadata-as-Code CLI). Needs git, Node.js/npm and Bun.
kcmd:
	test -d $(KC_REPO) || git clone --depth 1 https://github.com/GoogleCloudPlatform/knowledge-catalog $(KC_REPO)
	cd $(KC_REPO)/toolbox/mdcode && npm install && npm run build

# One-time: entry group + `okf-bundle` entry type + `okf` aspect type. Safe to re-run.
okf-setup:
	$(GCLOUD_ENV) && cd $(OKF_DEMO) && bun setup.ts --entry-group "$$KC_ENTRY_GROUP"

# Publish the bundle: one Knowledge Catalog entry per OKF file. Re-runs update in place.
okf-push:
	$(GCLOUD_ENV) && cd $(OKF_DEMO) && bun push.ts --bundle "$(BUNDLE)"

test:
	INTEGRATION_TEST=TRUE .venv/bin/pytest -q tests/test_runnability.py
	INTEGRATION_TEST=TRUE .venv/bin/pytest -q tests/integration

lint:
	.venv/bin/ruff check . && .venv/bin/ruff format --check .

.PHONY: install playground kcmd okf-setup okf-push test lint
