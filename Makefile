# PromoOps developer workflow. Python runs through uv; the stack runs through docker compose.
.DEFAULT_GOAL := help
COMPOSE := docker compose

.PHONY: help bootstrap up seed demo agent reconcile jobs web web-dev obs-up obs-down k8s-validate k8s-up k8s-deploy k8s-smoke k8s-gitops k8s-gitops-demo k8s-down test-failure perf screenshots ci-lint tf-validate scan scan-secrets scan-deps scan-config scan-images test-web test test-e2e lint format typecheck check down clean

help:
	@echo "bootstrap  install locked deps, create .env with generated local secrets"
	@echo "up         build images; start postgres, keycloak, migrations, MCP servers, api, ERP and carrier sims"
	@echo "seed       load deterministic synthetic data (idempotent)"
	@echo "demo       run the MCP client demo against the running stack"
	@echo "jobs       run all background jobs now (monitoring, alerts, integration checks, reconciliation)"
	@echo "test-web   browser E2E of the dashboard (needs make up, make seed)"
	@echo "web        the operations dashboard (container) is on http://localhost:5180; web-dev runs Vite"
	@echo "k8s-up     Kind cluster with the whole platform (k8s-validate, k8s-smoke, k8s-gitops, k8s-down)"
	@echo "scan       secret, dependency, IaC and image scans (ci-lint: workflows; tf-validate: Terraform)"
	@echo "obs-up     start Prometheus, Jaeger and Grafana and turn tracing on (obs-down to stop)"
	@echo "reconcile  resolve uncertain PO executions against the ERP (spec 4c)"
	@echo "agent      ask the agent a question: make agent Q=\"...\" (scripted provider unless PROMOOPS_AGENT_LLM_MODE=anthropic)"
	@echo "test       unit + integration + MCP contract tests (needs Docker for Testcontainers)"
	@echo "test-e2e   end-to-end tests against the running stack with real Keycloak tokens"
	@echo "lint / format / typecheck / check(=all three + test)"
	@echo "down       stop the stack (keeps data); clean = stop and delete volumes"

bootstrap:
	uv sync --frozen
	uv run python scripts/bootstrap/init_env.py

up:
	$(COMPOSE) up -d --build --wait

seed:
	$(COMPOSE) run --rm migrate python -m promoops.db.seed
	$(COMPOSE) run --rm legacy-erp python -m legacy_erp_sim seed
	$(COMPOSE) run --rm storage-seed

demo:
	uv run --env-file .env python -m promoops.demo

Q ?= I need 2,000 customized blue water bottles delivered to Miami within 10 business days. Can we fulfill this order?
agent:
	uv run --env-file .env python -m promoops.agent ask "$(Q)"

reconcile:
	$(COMPOSE) run --rm --no-deps orders-mcp python -m promoops.ops.reconcile

# Run every background job now (they also run on beat's schedule, spec 5).
jobs:
	for job in monitor_inventory monitor_orders monitor_shipments check_integrations reconcile_executions; do \
		$(COMPOSE) exec -T worker env -u PROMETHEUS_MULTIPROC_DIR celery -A promoops.monitoring.celery_app call promoops.jobs.$$job; done

# Operations dashboard (Vite dev server on http://localhost:5180; spec 5).
web:
	@echo "The dashboard container runs with the stack (make up): http://localhost:5180"

# Vite dev server with hot reload; stops the dashboard container first, they share port 5180.
web-dev:
	$(COMPOSE) stop web
	cd web && npm ci && npm run dev

# Observability stack (spec 6a): Prometheus :9090, Jaeger :16686, Grafana :3000 (admin / GRAFANA_ADMIN_PASSWORD).
obs-up:
	PROMOOPS_TRACING=true $(COMPOSE) --profile observability up -d --build --wait

obs-down:
	$(COMPOSE) --profile observability stop prometheus jaeger grafana
	$(COMPOSE) up -d --wait

# Browser E2E of the dashboard against the running stack (spec 5, FR-5-8). Logs in as the demo users.
test-web:
	cd web && npm ci && node --env-file=../.env node_modules/@playwright/test/cli.js test

# README screenshots from the running stack (spec 7b). Each run stores a quote, drafts a PO and adds one pending approval.
screenshots:
	cd web && npm ci && node --env-file=../.env node_modules/@playwright/test/cli.js test --config playwright.screenshots.config.ts

test:
	uv run pytest --cov --cov-report=term-missing:skip-covered

# Stops and restarts real containers to check degraded behaviour and recovery (spec 7a). Disruptive.
test-failure:
	PROMOOPS_REQUIRE_STACK=1 uv run --env-file .env pytest -m failure tests/failure -v

# Closed-loop load test against the running stack (spec 7a); results go to docs/performance/RESULTS.md.
perf:
	uv run --env-file .env python scripts/perf/load.py --clients 8 --seconds 20

test-e2e:
	uv run --env-file .env pytest -m e2e tests/e2e

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

typecheck:
	uv run mypy

check: lint typecheck test

# --------------------------------------------------------------------------------- Kubernetes (spec 6b)
KIND ?= kind
HELM ?= helm
KUBECTL ?= kubectl
K8S_ENV = KIND=$(KIND) HELM=$(HELM) KUBECTL=$(KUBECTL) uv run python scripts/k8s/kind_env.py
KUBE_VERSION ?= 1.33.0

# helm lint + render every environment + kubeconform (strict). Needs Docker (kubeconform image) and Helm.
k8s-validate:
	$(HELM) lint infrastructure/helm/promoops -f infrastructure/helm/promoops/values-kind.yaml
	$(HELM) lint infrastructure/helm/promoops -f infrastructure/helm/promoops/values-staging.yaml
	mkdir -p .k8s-render
	$(HELM) template promoops infrastructure/helm/promoops -n promoops-dev -f infrastructure/helm/promoops/values-kind.yaml > .k8s-render/kind.yaml
	$(HELM) template promoops infrastructure/helm/promoops -n promoops-staging -f infrastructure/helm/promoops/values-staging.yaml > .k8s-render/staging.yaml
	MSYS_NO_PATHCONV=1 docker run --rm -v "$(CURDIR)/.k8s-render:/r:ro" ghcr.io/yannh/kubeconform:v0.7.0 -strict -summary -kubernetes-version $(KUBE_VERSION) /r/kind.yaml /r/staging.yaml
	# The Argo CD manifests against the CRD schemas of the public catalog (datreeio/CRDs-catalog).
	MSYS_NO_PATHCONV=1 docker run --rm -v "$(CURDIR)/infrastructure/gitops:/g:ro" ghcr.io/yannh/kubeconform:v0.7.0 -strict -summary -schema-location default -schema-location 'https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json' /g

# Kind cluster + local registry + metrics-server + images (by digest) + Secret + Helm release.
# Stop the Compose stack first on small machines (make down): both together exceed 8 GB.
k8s-up:
	$(K8S_ENV) cluster
	$(K8S_ENV) metrics-server
	$(K8S_ENV) images
	$(K8S_ENV) secrets
	$(K8S_ENV) deploy

k8s-deploy:
	$(K8S_ENV) deploy

k8s-smoke:
	uv run --env-file .env pytest -m k8s tests/k8s

# Argo CD + a read-only Git daemon serving a git-ignored mirror (a snapshot of the chart) + the Applications.
k8s-gitops:
	$(K8S_ENV) argocd
	$(K8S_ENV) gitops

# A committed change and its rollback (git revert), each reconciled by Argo CD from the local mirror.
k8s-gitops-demo:
	$(K8S_ENV) gitops-demo

k8s-down:
	$(K8S_ENV) down

# ------------------------------------------------------------------------------- CI, IaC, scans (spec 6c)
# Tools run as pinned containers, so CI and a developer machine run exactly the same versions.
DOCKER_RUN = MSYS_NO_PATHCONV=1 docker run --rm -v "$(CURDIR):/src" -w /src
TRIVY = aquasec/trivy:0.77.0
TERRAFORM ?= terraform
TF_DIRS = infrastructure/terraform/environments/staging

ci-lint:
	$(DOCKER_RUN) rhysd/actionlint:1.7.12 -color

# fmt + init -backend=false + validate. No AWS credentials and no plan or apply, ever (spec 6c, FR-6c-6).
tf-validate:
	$(TERRAFORM) fmt -check -recursive infrastructure/terraform
	for d in $(TF_DIRS); do $(TERRAFORM) -chdir=$$d init -backend=false -input=false -no-color >/dev/null && $(TERRAFORM) -chdir=$$d validate -no-color || exit 1; done

scan: scan-secrets scan-deps scan-config scan-images

# Every commit in the history, not just the working tree.
scan-secrets:
	$(DOCKER_RUN) zricethezav/gitleaks:v8.30.1 git --redact --no-banner --config /src/.gitleaks.toml /src

# Locked Python dependencies (third-party only) and the dashboard's npm tree.
scan-deps:
	mkdir -p .scan
	uv export --frozen --no-hashes --no-emit-workspace --no-dev --format requirements-txt > .scan/requirements.txt
	uvx pip-audit==2.9.0 -r .scan/requirements.txt --progress-spinner off
	cd web && npm audit --audit-level=high --omit=dev

# Misconfigurations in Dockerfiles, Compose, the Helm chart and Terraform (HIGH and CRITICAL fail).
scan-config:
	$(DOCKER_RUN) -v trivy-cache:/root/.cache $(TRIVY) config --severity HIGH,CRITICAL --exit-code 1 --ignorefile /src/.trivyignore.yaml --skip-dirs web/node_modules --skip-dirs .venv --skip-dirs .gitops --skip-dirs .mypy_cache --skip-dirs .k8s-render --skip-dirs "**/.terraform/modules/*/examples" /src

# Every image built here; fixable HIGH/CRITICAL vulnerabilities fail.
scan-images:
	# Placeholders are enough to build (and CI has no .env): images never contain secrets.
	docker compose --env-file .env.example build migrate legacy-erp carrier-sim catalog-sim web
	for img in promoops:local promoops-legacy-erp:local promoops-carrier-sim:local promoops-catalog-sim:local promoops-web:local; do \
		MSYS_NO_PATHCONV=1 docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v trivy-cache:/root/.cache $(TRIVY) image \
		  --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 --ignorefile /dev/null --scanners vuln $$img || exit 1; done

down:
	$(COMPOSE) --profile observability --profile tools down

clean:
	$(COMPOSE) --profile observability --profile tools down -v
