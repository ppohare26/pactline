# Pactline developer commands. Run `make help` for the list.
SHELL := /bin/bash
.DEFAULT_GOAL := help
UV ?= uv
COMPOSE ?= docker compose

.PHONY: help setup env up down up-full logs ps lint format typecheck test test-integration test-all \
        cov design-check security check clean

help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

# ---------------------------------------------------------------- setup
setup: env ## Install Python 3.12 + dependencies and git hooks
	$(UV) sync
	$(UV) run pre-commit install
	@echo "Setup done. Next: make up && make test"

env: ## Create .env from .env.example with a random local DB password (never overwrites)
	@if [ -f .env ]; then echo ".env exists, leaving it alone"; else \
	  sed "s/^PACTLINE_PG_PASSWORD=.*/PACTLINE_PG_PASSWORD=$$(openssl rand -hex 16)/" .env.example > .env; \
	  chmod 600 .env; echo "Created .env with a random PACTLINE_PG_PASSWORD"; fi

# ---------------------------------------------------------------- services
up: env ## Start PostgreSQL (the only container in day-to-day dev) and wait until healthy
	$(COMPOSE) up -d --wait postgres
	$(UV) run pactline doctor

down: ## Stop containers (the data volume is kept)
	$(COMPOSE) --profile full down

up-full: env ## Build the app image and run the full-profile smoke test (as CI does)
	$(COMPOSE) --profile full up --build --abort-on-container-exit --exit-code-from app

logs: ## Follow container logs
	$(COMPOSE) logs -f

ps: ## Show containers and their memory use
	$(COMPOSE) ps
	@docker stats --no-stream $$($(COMPOSE) ps -q) 2>/dev/null || true

# ---------------------------------------------------------------- quality
lint: ## Ruff lint + format check
	$(UV) run ruff check .
	$(UV) run ruff format --check .

format: ## Auto-format and fix lint where safe
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

typecheck: ## mypy (strict)
	$(UV) run mypy

test: ## Unit + design tests (no services needed)
	$(UV) run pytest

test-integration: ## Integration tests (needs `make up`)
	$(UV) run pytest -m integration

test-all: ## Every test, including integration
	$(UV) run pytest -m ""

cov: ## Tests with a coverage report
	$(UV) run pytest --cov --cov-report=term-missing --cov-report=xml

design-check: ## Stage 1 design checks: contracts + traceability
	$(UV) run python scripts/validate_contracts.py
	$(UV) run python scripts/check_traceability.py

security: ## Secret scan, static analysis, dependency audit
	gitleaks git --redact --no-banner .
	$(UV) run bandit -q -c pyproject.toml -r src scripts
	$(UV) run pip-audit --skip-editable --progress-spinner off

check: lint typecheck test design-check ## Everything CI runs that needs no services

clean: ## Remove tool caches and build output (keeps .env, .venv and data/)
	rm -rf .pytest_cache .mypy_cache .ruff_cache htmlcov dist build
	rm -f coverage.xml .coverage
