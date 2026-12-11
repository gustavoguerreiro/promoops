# PromoOps developer workflow. Python runs through uv; the stack runs through docker compose.
.DEFAULT_GOAL := help
COMPOSE := docker compose

.PHONY: help bootstrap up seed demo agent reconcile test test-e2e lint format typecheck check down clean

help:
	@echo "bootstrap  install locked deps, create .env with generated local secrets"
	@echo "up         build images; start postgres, keycloak, migrations, MCP servers, api, ERP and carrier sims"
	@echo "seed       load deterministic synthetic data (idempotent)"
	@echo "demo       run the MCP client demo against the running stack"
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

test:
	uv run pytest --cov --cov-report=term-missing:skip-covered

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

down:
	$(COMPOSE) down

clean:
	$(COMPOSE) down -v
